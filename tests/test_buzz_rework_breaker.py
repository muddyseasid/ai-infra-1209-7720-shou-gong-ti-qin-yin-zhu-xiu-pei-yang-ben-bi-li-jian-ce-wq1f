"""Unit tests for buzz_rework_breaker priority arbitration and auto-rollback."""

import unittest

from violin_luthier_ab.buzz_rework_breaker import (
    DEFAULT_BREAKER_RULES,
    arbitrate_breaker_rules,
    evaluate_and_apply_breaker,
)
from violin_luthier_ab.luthier_store import LuthierRegistryStore, RegistryHashMismatchError
from violin_luthier_ab.tone_srm_monitor import analyze_tone_telemetry
from violin_luthier_ab.violin_exp_registry import BreakerPolicySpec, publish_experiment_edition


def _seed_spec():
    return {
        "registry_id": "workshop-soundpost-ab",
        "breaker_policy": {
            "max_buzz_rework_rate": 0.14,
            "max_rework_zscore": 2.75,
            "srm_chi2_critical": 6.635,
            "min_arm_samples": 15,
        },
        "layers": [
            {
                "layer_id": "luthier_matching_algo",
                "layer_salt": "salt-l1",
                "mutex_domain": "dispatch_core",
                "priority": 100,
                "effective_start": 100,
                "effective_end": 5000,
                "active": True,
                "tripped": False,
                "fallback_arm": "control_master",
                "arms": [
                    {"arm_id": "control_master", "weight": 0.5},
                    {"arm_id": "treat_acoustic_nn", "weight": 0.5},
                ],
            }
        ],
    }


class TestBuzzReworkBreaker(unittest.TestCase):
    def test_breaker_arbitration_order_independent(self):
        # Telemetry breaches ALL three rules simultaneously; priority 300 must always win.
        tel = analyze_tone_telemetry(
            layer_id="luthier_matching_algo",
            control_arm="control_master",
            treatment_arm="treat_acoustic_nn",
            observed_counts={"control_master": 180, "treat_acoustic_nn": 60},
            expected_weights={"control_master": 0.5, "treat_acoustic_nn": 0.5},
            control_buzz_rates=[0.04] * 16,
            treatment_buzz_rates=[0.24] * 16,
        )
        policy = BreakerPolicySpec()
        w1, h1 = arbitrate_breaker_rules(tel, policy, rules=DEFAULT_BREAKER_RULES)
        w2, h2 = arbitrate_breaker_rules(tel, policy, rules=tuple(reversed(DEFAULT_BREAKER_RULES)))
        self.assertIsNotNone(w1)
        self.assertEqual(w1.rule_id, "CRITICAL_REWORK_RATE_BREACH")
        self.assertEqual(w1, w2)
        self.assertEqual([x.rule_id for x in h1], [x.rule_id for x in h2])
        self.assertEqual(len(h1), 3)

    def test_auto_trip_updates_registry_hash_and_logs_trip(self):
        store = LuthierRegistryStore(":memory:")
        try:
            r1 = publish_experiment_edition(store, _seed_spec(), expected_revision=0)
            tel = analyze_tone_telemetry(
                layer_id="luthier_matching_algo",
                control_arm="control_master",
                treatment_arm="treat_acoustic_nn",
                observed_counts={"control_master": 120, "treat_acoustic_nn": 120},
                expected_weights={"control_master": 0.5, "treat_acoustic_nn": 0.5},
                control_buzz_rates=[0.04] * 16,
                treatment_buzz_rates=[0.26] * 16,
            )
            dec = evaluate_and_apply_breaker(tel, r1.edition, store=store)
            self.assertTrue(dec.tripped)
            self.assertEqual(dec.status_code, "BREAKER_TRIPPED")
            self.assertIsNotNone(dec.new_config_hash)
            self.assertNotEqual(dec.new_config_hash, r1.edition.config_hash)
            self.assertEqual(dec.new_revision, 2)
            self.assertEqual(len(store.query_trip_history()), 1)

            # Using old edition after trip must fail stale config_hash guard.
            with self.assertRaises(RegistryHashMismatchError):
                evaluate_and_apply_breaker(tel, r1.edition, store=store)
        finally:
            store.close()

    def test_healthy_telemetry_remains_clear(self):
        store = LuthierRegistryStore(":memory:")
        try:
            r1 = publish_experiment_edition(store, _seed_spec(), expected_revision=0)
            tel = analyze_tone_telemetry(
                layer_id="luthier_matching_algo",
                control_arm="control_master",
                treatment_arm="treat_acoustic_nn",
                observed_counts={"control_master": 100, "treat_acoustic_nn": 102},
                expected_weights={"control_master": 0.5, "treat_acoustic_nn": 0.5},
                control_buzz_rates=[0.04, 0.05] * 8,
                treatment_buzz_rates=[0.03, 0.04] * 8,
            )
            dec = evaluate_and_apply_breaker(tel, r1.edition, store=store)
            self.assertFalse(dec.tripped)
            self.assertEqual(dec.status_code, "BREAKER_CLEAR")
        finally:
            store.close()

    def test_insufficient_samples_holds_without_tripping(self):
        store = LuthierRegistryStore(":memory:")
        try:
            r1 = publish_experiment_edition(store, _seed_spec(), expected_revision=0)
            tel = analyze_tone_telemetry(
                layer_id="luthier_matching_algo",
                control_arm="control_master",
                treatment_arm="treat_acoustic_nn",
                observed_counts={"control_master": 5, "treat_acoustic_nn": 5},
                expected_weights={"control_master": 0.5, "treat_acoustic_nn": 0.5},
                control_buzz_rates=[0.04] * 5,
                treatment_buzz_rates=[0.40] * 5,
            )
            dec = evaluate_and_apply_breaker(tel, r1.edition, store=store)
            self.assertFalse(dec.tripped)
            self.assertEqual(dec.status_code, "INSUFFICIENT_SAMPLES_HOLD")
        finally:
            store.close()

    def test_empty_bucket_guard_skips_trip_safely(self):
        store = LuthierRegistryStore(":memory:")
        try:
            r1 = publish_experiment_edition(store, _seed_spec(), expected_revision=0)
            tel = analyze_tone_telemetry(
                layer_id="luthier_matching_algo",
                control_arm="control_master",
                treatment_arm="treat_acoustic_nn",
                observed_counts={},
                expected_weights={"control_master": 0.5, "treat_acoustic_nn": 0.5},
                control_buzz_rates=[],
                treatment_buzz_rates=[],
            )
            dec = evaluate_and_apply_breaker(tel, r1.edition, store=store)
            self.assertFalse(dec.tripped)
            self.assertEqual(dec.status_code, "EMPTY_BUCKET_GUARD")
        finally:
            store.close()

    def test_srm_only_breach_triggers_srm_rule(self):
        tel = analyze_tone_telemetry(
            layer_id="luthier_matching_algo",
            control_arm="control_master",
            treatment_arm="treat_acoustic_nn",
            observed_counts={"control_master": 180, "treat_acoustic_nn": 60},
            expected_weights={"control_master": 0.5, "treat_acoustic_nn": 0.5},
            control_buzz_rates=[0.04] * 16,
            treatment_buzz_rates=[0.04] * 16,
        )
        winner, _ = arbitrate_breaker_rules(tel, BreakerPolicySpec())
        self.assertIsNotNone(winner)
        self.assertEqual(winner.rule_id, "SRM_CHI2_BREACH")
