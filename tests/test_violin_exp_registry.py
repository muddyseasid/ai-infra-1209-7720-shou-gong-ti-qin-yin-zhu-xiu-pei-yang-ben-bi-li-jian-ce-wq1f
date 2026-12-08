"""Unit tests for violin_exp_registry versioning, overlap detection, and optimistic locks."""

import unittest

from violin_luthier_ab.luthier_store import (
    LuthierRegistryStore,
    RegistryHashMismatchError,
    RegistryRevisionConflictError,
)
from violin_luthier_ab.violin_exp_registry import (
    assert_registry_hash_current,
    compute_registry_hash,
    ensure_initial_edition,
    get_current_edition,
    publish_experiment_edition,
    trip_layer_circuit_breaker,
)


def _layer_dict(lid: str, domain: str, prio: int, start: int, end: int):
    return {
        "layer_id": lid,
        "layer_salt": f"salt-{lid}",
        "mutex_domain": domain,
        "priority": prio,
        "effective_start": start,
        "effective_end": end,
        "active": True,
        "tripped": False,
        "fallback_arm": "ctrl",
        "arms": [{"arm_id": "ctrl", "weight": 0.5}, {"arm_id": "treat", "weight": 0.5}],
    }


class TestViolinExpRegistry(unittest.TestCase):
    def test_optimistic_lock_rejects_stale_revision(self):
        store = LuthierRegistryStore(":memory:")
        try:
            spec1 = {"registry_id": "workshop-soundpost-ab", "layers": [_layer_dict("l1", "core", 100, 100, 500)]}
            ed1 = ensure_initial_edition(store, spec1)
            self.assertEqual(ed1.revision, 1)

            spec2 = {"registry_id": "workshop-soundpost-ab", "layers": [_layer_dict("l1", "core", 150, 100, 500)]}
            r2 = publish_experiment_edition(store, spec2, expected_revision=1)
            self.assertEqual(r2.edition.revision, 2)

            with self.assertRaises(RegistryRevisionConflictError):
                publish_experiment_edition(store, spec2, expected_revision=1)
            self.assertEqual(get_current_edition(store).revision, 2)
        finally:
            store.close()

    def test_overlapping_layer_windows_flagged(self):
        store = LuthierRegistryStore(":memory:")
        try:
            spec = {
                "registry_id": "workshop-soundpost-ab",
                "layers": [
                    _layer_dict("l_old", "dispatch_core", 100, 1000, 3000),
                    _layer_dict("l_new", "dispatch_core", 200, 2000, 4000),
                ],
            }
            receipt = publish_experiment_edition(store, spec, expected_revision=0)
            self.assertEqual(len(receipt.edition.overlap_conflicts), 1)
            conflict = receipt.edition.overlap_conflicts[0]
            self.assertEqual(conflict.marker_code, "OVERLAPPING_EFFECTIVE_WINDOW")
            self.assertEqual((conflict.overlap_start, conflict.overlap_end), (2000, 3000))
        finally:
            store.close()

    def test_adjacent_half_open_windows_do_not_overlap(self):
        store = LuthierRegistryStore(":memory:")
        try:
            spec = {
                "registry_id": "workshop-soundpost-ab",
                "layers": [
                    _layer_dict("l_a", "dispatch_core", 100, 1000, 2000),
                    _layer_dict("l_b", "dispatch_core", 100, 2000, 3000),
                ],
            }
            receipt = publish_experiment_edition(store, spec, expected_revision=0)
            self.assertEqual(len(receipt.edition.overlap_conflicts), 0)
        finally:
            store.close()

    def test_trip_layer_circuit_breaker_rotates_hash_and_records_propagation(self):
        store = LuthierRegistryStore(":memory:")
        try:
            spec = {"registry_id": "workshop-soundpost-ab", "layers": [_layer_dict("l1", "core", 100, 100, 500)]}
            ed1 = ensure_initial_edition(store, spec)
            trip_rec = trip_layer_circuit_breaker(
                store,
                registry_id="workshop-soundpost-ab",
                layer_id="l1",
                trigger_rule="CRITICAL_REWORK_RATE_BREACH",
                rework_rate=0.25,
                rework_zscore=5.1,
                srm_chi2=0.2,
            )
            self.assertTrue(trip_rec.edition.layers[0].tripped)
            self.assertNotEqual(trip_rec.edition.config_hash, ed1.config_hash)
            with self.assertRaises(RegistryHashMismatchError):
                assert_registry_hash_current(store, ed1.config_hash)
            events = store.query_propagation_events()
            self.assertEqual(events[-1]["event_kind"], "BREAKER_TRIPPED:CRITICAL_REWORK_RATE_BREACH")
        finally:
            store.close()

    def test_canonical_hash_order_invariant_across_layer_order(self):
        s_a = {
            "registry_id": "reg",
            "layers": [_layer_dict("l1", "d1", 100, 10, 20), _layer_dict("l2", "d2", 90, 10, 20)],
        }
        s_b = {
            "registry_id": "reg",
            "layers": [_layer_dict("l2", "d2", 90, 10, 20), _layer_dict("l1", "d1", 100, 10, 20)],
        }
        self.assertEqual(compute_registry_hash(s_a), compute_registry_hash(s_b))

    def test_rejects_inverted_window_or_empty_arms(self):
        store = LuthierRegistryStore(":memory:")
        try:
            bad_win = {"registry_id": "reg", "layers": [_layer_dict("l1", "d1", 100, 500, 200)]}
            with self.assertRaises(ValueError):
                publish_experiment_edition(store, bad_win, expected_revision=0)
            bad_arm = _layer_dict("l2", "d1", 100, 100, 500)
            bad_arm["arms"] = []
            with self.assertRaises(ValueError):
                publish_experiment_edition(store, {"registry_id": "reg", "layers": [bad_arm]}, expected_revision=0)
        finally:
            store.close()
