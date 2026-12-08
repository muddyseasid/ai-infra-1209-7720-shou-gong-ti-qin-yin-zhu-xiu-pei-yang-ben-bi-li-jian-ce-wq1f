"""Unit tests for soundpost_ortho_matrix deterministic bucketing and mutex arbitration."""

import unittest

from violin_luthier_ab.luthier_req_router import AcousticTicket
from violin_luthier_ab.luthier_store import LuthierRegistryStore, RegistryHashMismatchError
from violin_luthier_ab.soundpost_ortho_matrix import (
    assign_orthogonal_layers,
    resolve_domain_mutex_winners,
    select_arm_by_salt,
    sha256_bucket_index,
)
from violin_luthier_ab.violin_exp_registry import (
    ArmWeightSpec,
    BreakerPolicySpec,
    ExperimentEdition,
    ExperimentLayerSpec,
    publish_experiment_edition,
)


def _layer(lid: str, domain: str, prio: int, start: int = 100, end: int = 500, tripped: bool = False) -> ExperimentLayerSpec:
    return ExperimentLayerSpec(
        layer_id=lid,
        layer_salt=f"salt-{lid}",
        mutex_domain=domain,
        priority=prio,
        effective_start=start,
        effective_end=end,
        active=True,
        tripped=tripped,
        fallback_arm="ctrl",
        arms=(ArmWeightSpec("ctrl", 0.5), ArmWeightSpec("treat", 0.5)),
    )


def _ticket(tid: str = "T-1", key: str = "player-1:violin") -> AcousticTicket:
    return AcousticTicket(tid, "player-1", key, "violin", "wolf_tone", (30.0, 15.5, 48.0, 23.0), True)


class TestSoundpostOrthoMatrix(unittest.TestCase):
    def test_deterministic_sha256_bucket_consistency(self):
        b1 = sha256_bucket_index("salt-a", "player-99:violin")
        b2 = sha256_bucket_index("salt-a", "player-99:violin")
        self.assertEqual(b1, b2)
        self.assertTrue(0 <= b1 < 10_000)

        arm1, slot1 = select_arm_by_salt("salt-a", "player-99:violin", (ArmWeightSpec("ctrl", 0.5), ArmWeightSpec("treat", 0.5)))
        arm2, slot2 = select_arm_by_salt("salt-a", "player-99:violin", (ArmWeightSpec("treat", 0.5), ArmWeightSpec("ctrl", 0.5)))
        self.assertEqual((arm1, slot1), (arm2, slot2))

    def test_mutex_arbitration_order_independent(self):
        # Shuffling contending layer order must still pick priority=250 over 120 and 80.
        l_low = _layer("layer_c", "dispatch_core", 80)
        l_mid = _layer("layer_b", "dispatch_core", 120)
        l_high = _layer("layer_a", "dispatch_core", 250)
        l_ortho = _layer("layer_ortho", "acoustic_tuning", 50)

        w1, c1 = resolve_domain_mutex_winners([l_low, l_mid, l_high, l_ortho], dispatch_epoch=200)
        w2, c2 = resolve_domain_mutex_winners([l_high, l_ortho, l_low, l_mid], dispatch_epoch=200)

        self.assertEqual([w.layer_id for w in w1], [w.layer_id for w in w2])
        self.assertEqual([w.layer_id for w in w1], ["layer_ortho", "layer_a"])
        self.assertEqual(c1[0].suppressed_layers, ("layer_b", "layer_c"))
        self.assertEqual(c1, c2)

    def test_half_open_effective_window_eligibility(self):
        lyr = _layer("w-layer", "core", 100, start=1000, end=2000)
        w_at_start, _ = resolve_domain_mutex_winners([lyr], dispatch_epoch=1000)
        w_at_end, _ = resolve_domain_mutex_winners([lyr], dispatch_epoch=2000)
        self.assertEqual(len(w_at_start), 1)
        self.assertEqual(len(w_at_end), 0)

    def test_tripped_layer_forces_fallback_arm(self):
        ed = ExperimentEdition(
            registry_id="reg",
            revision=1,
            config_hash="h1",
            breaker_policy=BreakerPolicySpec(),
            layers=(_layer("main", "core", 100, tripped=True),),
        )
        out = assign_orthogonal_layers("b1", [_ticket()], dispatch_epoch=200, edition=ed)
        self.assertEqual(out.decisions[0].assigned_arm, "ctrl")
        self.assertTrue(out.decisions[0].tripped_fallback)
        self.assertEqual(out.decisions[0].reason_code, "BREAKER_FALLBACK_ACTIVE")

    def test_registry_hash_change_invalidates_route_cache(self):
        store = LuthierRegistryStore(":memory:")
        try:
            spec = {
                "registry_id": "workshop-soundpost-ab",
                "breaker_policy": {},
                "layers": [_layer("main", "core", 100).to_dict()],
            }
            r1 = publish_experiment_edition(store, spec, expected_revision=0)
            t = [_ticket()]
            o1 = assign_orthogonal_layers("b-cache", t, 200, r1.edition, store=store)
            o2 = assign_orthogonal_layers("b-cache", t, 200, r1.edition, store=store)
            self.assertFalse(o1.cache_hit)
            self.assertTrue(o2.cache_hit)

            spec2 = {
                "registry_id": "workshop-soundpost-ab",
                "breaker_policy": {},
                "layers": [_layer("main", "core", 100, tripped=True).to_dict()],
            }
            r2 = publish_experiment_edition(store, spec2, expected_revision=r1.edition.revision)
            self.assertGreaterEqual(r2.evicted_cache_rows, 1)

            with self.assertRaises(RegistryHashMismatchError):
                assign_orthogonal_layers("b-cache", t, 200, r1.edition, store=store)

            o3 = assign_orthogonal_layers("b-cache", t, 200, r2.edition, store=store)
            self.assertFalse(o3.cache_hit)
            self.assertTrue(o3.decisions[0].tripped_fallback)
        finally:
            store.close()

    def test_empty_ticket_batch_returns_explicit_status(self):
        ed = ExperimentEdition("reg", 1, "h1", BreakerPolicySpec(), (_layer("main", "core", 100),))
        out = assign_orthogonal_layers("b-empty", [], 200, ed)
        self.assertEqual(out.status_code, "EMPTY_TICKET_BATCH")
        self.assertEqual(len(out.decisions), 0)
