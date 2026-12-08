"""Tests for system-adjudicated adaptive noise suppression and review basis."""

import json
import unittest

from violin_luthier_ab.adaptive_noise_policy import (
    SCALE_HEAVY,
    SCALE_LIGHT,
    SCALE_MEDIUM,
    SCALE_OFF,
    adjudicate_noise_suppression,
    apply_noise_suppression,
    classify_noise_pattern,
)


def _gradual(n: int = 16) -> list[float]:
    return [round(0.03 + i * 0.01, 4) for i in range(n)]


def _burst() -> list[float]:
    return [0.04, 0.05, 0.03, 0.06, 0.04, 0.05, 0.92, 0.04,
            0.05, 0.04, 0.05, 0.88, 0.04, 0.03, 0.05, 0.04]


class TestNoisePatternClassification(unittest.TestCase):
    def test_gradual_seasonal_tide_detected(self):
        report = classify_noise_pattern(_gradual())
        self.assertEqual(report.pattern_code, "GRADUAL_TIDE")
        self.assertTrue(report.gradual_tide_detected)
        self.assertFalse(report.burst_detected)
        self.assertGreater(report.norm_drift, 1.2)
        self.assertGreater(report.rising_step_fraction, 0.6)

    def test_burst_pop_detected_without_gradual(self):
        report = classify_noise_pattern(_burst())
        self.assertEqual(report.pattern_code, "BURST_DOMINANT")
        self.assertTrue(report.burst_detected)
        self.assertEqual(set(report.burst_indices), {6, 11})
        self.assertFalse(report.gradual_tide_detected)

    def test_stable_and_zero_series(self):
        stable = [0.03, 0.04, 0.03, 0.04, 0.02, 0.03, 0.04, 0.03,
                  0.03, 0.04, 0.02, 0.03, 0.04, 0.03, 0.03, 0.03]
        self.assertEqual(classify_noise_pattern(stable).pattern_code, "STABLE")
        zero = classify_noise_pattern([0.0] * 16)
        self.assertEqual(zero.pattern_code, "STABLE")
        self.assertFalse(zero.burst_detected)
        self.assertFalse(zero.gradual_tide_detected)

    def test_mixed_burst_and_gradual(self):
        series = _gradual()
        series[14] = 1.1  # isolated hard pop on top of the trend
        report = classify_noise_pattern(series)
        self.assertEqual(report.pattern_code, "MIXED_BURST_AND_GRADUAL")
        self.assertTrue(report.burst_detected and report.gradual_tide_detected)


class TestScaleAdjudicationAndSuppression(unittest.TestCase):
    def test_burst_adjudicates_heavy_and_removes_spikes(self):
        decision = adjudicate_noise_suppression(_burst(), arm_id="treat_acoustic_nn")
        self.assertEqual(decision.scale_code, SCALE_HEAVY)
        self.assertEqual(decision.decision_rule_id, "NOISE_SCALE_BURST_HEAVY")
        self.assertEqual(decision.smooth_window, 5)
        self.assertIsNotNone(decision.clip_robust_z)
        # Reviewable basis: rule entries, input fingerprint and stable hash.
        self.assertTrue(decision.input_fingerprint)
        self.assertEqual(len(decision.basis_hash), 16)
        self.assertTrue(any(b.rule_id == decision.decision_rule_id for b in decision.basis))
        self.assertIn("重手抑噪", decision.rationale_zh)

        trace = apply_noise_suppression(_burst(), decision)
        self.assertIn(6, trace.clipped_indices)
        self.assertIn(11, trace.clipped_indices)
        self.assertLess(max(trace.cleaned), 0.12)
        self.assertLess(trace.mean_after, 0.08)
        # The extreme burst peak is gone while the series stays finite.
        self.assertTrue(all(abs(v) < 1.0 for v in trace.cleaned))

    def test_gradual_adjudicates_light_and_preserves_trend(self):
        decision = adjudicate_noise_suppression(_gradual())
        self.assertEqual(decision.scale_code, SCALE_LIGHT)
        self.assertEqual(decision.decision_rule_id, "NOISE_SCALE_GRADUAL_TIDE_LIGHT")
        self.assertEqual(decision.smooth_window, 3)
        self.assertIsNone(decision.clip_robust_z)
        trace = apply_noise_suppression(_gradual(), decision)
        # Trend endpoints and overall rise survive the light smoothing.
        self.assertGreater(trace.cleaned[-1] - trace.cleaned[0], 0.12)
        self.assertAlmostEqual(trace.mean_after, 0.105, places=2)
        self.assertIn("渐进杂音潮", decision.rationale_zh)

    def test_stable_adjudicates_off(self):
        decision = adjudicate_noise_suppression([0.04] * 16)
        self.assertEqual(decision.scale_code, SCALE_OFF)
        trace = apply_noise_suppression([0.04] * 16, decision)
        self.assertEqual(trace.cleaned, tuple([0.04] * 16))
        self.assertEqual(trace.clipped_indices, ())

    def test_mixed_adjudicates_medium(self):
        series = _gradual()
        series[6] = 0.9
        decision = adjudicate_noise_suppression(series)
        self.assertEqual(decision.scale_code, SCALE_MEDIUM)
        self.assertEqual(decision.decision_rule_id, "NOISE_SCALE_MIXED_TREND_PRESERVING")

    def test_basis_hash_deterministic_and_series_sensitive(self):
        d1 = adjudicate_noise_suppression(_burst())
        d2 = adjudicate_noise_suppression(_burst())
        self.assertEqual(d1.basis_hash, d2.basis_hash)
        d3 = adjudicate_noise_suppression(_gradual())
        self.assertNotEqual(d1.basis_hash, d3.basis_hash)
        # Decision is JSON-serializable for the review record.
        blob = json.dumps(d1.to_dict(), ensure_ascii=False)
        self.assertIn("basis_hash", blob)

    def test_custom_scale_config_overrides(self):
        cfg = {"scales": {SCALE_HEAVY: {"window": 7, "clip_robust_z": 3.0}}}
        decision = adjudicate_noise_suppression(_burst(), cfg=cfg)
        self.assertEqual(decision.scale_code, SCALE_HEAVY)
        self.assertEqual(decision.smooth_window, 7)
        self.assertEqual(decision.clip_robust_z, 3.0)

    def test_non_finite_raises(self):
        with self.assertRaises(ValueError):
            adjudicate_noise_suppression([0.1, float("inf"), 0.2, 0.3, 0.4])


if __name__ == "__main__":
    unittest.main()
