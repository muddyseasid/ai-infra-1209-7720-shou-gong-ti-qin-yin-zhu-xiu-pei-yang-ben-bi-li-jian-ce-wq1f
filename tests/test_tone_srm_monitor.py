"""Unit tests for tone_srm_monitor chi-square SRM and Welford buzz statistics."""

import math
import unittest

from violin_luthier_ab.tone_srm_monitor import (
    analyze_tone_telemetry,
    compute_srm_chi_square,
    welford_buzz_stats,
)


class TestToneSrmMonitor(unittest.TestCase):
    def test_welford_large_offset_and_constant_series(self):
        # Offset 1e8 breaks naive E[x^2] - E[x]^2; Welford yields exact variance and zero_variance flag.
        offset = 1e8
        deltas = [0.02, 0.04, 0.06, 0.08]
        stats = welford_buzz_stats([offset + d for d in deltas], eps=1e-8)
        expected_var = sum((d - 0.05) ** 2 for d in deltas) / len(deltas)
        self.assertAlmostEqual(stats.mean, offset + 0.05, places=6)
        self.assertAlmostEqual(stats.variance, expected_var, places=9)
        self.assertFalse(stats.zero_variance)

        const_stats = welford_buzz_stats([10000.05] * 10, eps=1e-8)
        self.assertTrue(const_stats.zero_variance)
        self.assertEqual(const_stats.variance, 0.0)
        self.assertAlmostEqual(const_stats.std_safe, 1e-4, places=10)

    def test_srm_chi_square_detects_imbalance_and_accepts_balanced(self):
        ok = compute_srm_chi_square({"ctrl": 502, "treat": 498}, {"ctrl": 0.5, "treat": 0.5})
        self.assertFalse(ok.srm_detected)
        self.assertEqual(ok.status_code, "OK")
        self.assertAlmostEqual(ok.chi2_statistic, 0.016, places=6)

        bad = compute_srm_chi_square({"ctrl": 750, "treat": 250}, {"ctrl": 0.5, "treat": 0.5})
        self.assertTrue(bad.srm_detected)
        self.assertEqual(bad.status_code, "SRM_DETECTED")
        self.assertAlmostEqual(bad.chi2_statistic, 250.0, places=6)

    def test_srm_empty_bucket_guard_no_zero_division(self):
        empty_obs = compute_srm_chi_square({"ctrl": 0, "treat": 0}, {"ctrl": 0.5, "treat": 0.5})
        self.assertEqual(empty_obs.status_code, "EMPTY_BUCKET_GUARD")
        self.assertFalse(empty_obs.srm_detected)

        empty_weights = compute_srm_chi_square({"ctrl": 10}, {})
        self.assertEqual(empty_weights.status_code, "EMPTY_BUCKET_GUARD")

    def test_analyze_tone_telemetry_with_empty_series(self):
        rep = analyze_tone_telemetry(
            layer_id="l1",
            control_arm="ctrl",
            treatment_arm="treat",
            observed_counts={"ctrl": 100, "treat": 100},
            expected_weights={"ctrl": 0.5, "treat": 0.5},
            control_buzz_rates=[],
            treatment_buzz_rates=[0.1, 0.2],
        )
        self.assertEqual(rep.status_code, "EMPTY_BUCKET_GUARD")
        self.assertEqual(rep.rework_zscore, 0.0)

    def test_analyze_tone_telemetry_detects_buzz_spike_zscore(self):
        ctrl = [0.04, 0.05, 0.04, 0.05, 0.04, 0.05] * 3
        treat = [0.22, 0.24, 0.25, 0.23, 0.21, 0.24] * 3
        rep = analyze_tone_telemetry(
            layer_id="l1",
            control_arm="ctrl",
            treatment_arm="treat",
            observed_counts={"ctrl": 100, "treat": 100},
            expected_weights={"ctrl": 0.5, "treat": 0.5},
            control_buzz_rates=ctrl,
            treatment_buzz_rates=treat,
        )
        self.assertEqual(rep.status_code, "OK")
        self.assertGreater(rep.rework_zscore, 10.0)
        self.assertTrue(math.isfinite(rep.rework_zscore))

    def test_rejects_non_finite_buzz_values(self):
        with self.assertRaises(ValueError):
            welford_buzz_stats([0.05, float("inf")])
