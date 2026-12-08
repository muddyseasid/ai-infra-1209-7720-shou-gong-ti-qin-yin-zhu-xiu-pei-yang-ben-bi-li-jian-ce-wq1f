"""Unit tests for strings_uplift_eval Welch intervals and empty/zero-var protection."""

import math
import unittest

from violin_luthier_ab.strings_uplift_eval import (
    ArmOutcomeSeries,
    compute_welch_uplift,
    evaluate_stratified_uplift,
    summarize_series_welford,
)


class TestStringsUpliftEval(unittest.TestCase):
    def test_welch_uplift_significant_improvement(self):
        ctrl = ArmOutcomeSeries("ctrl", (0.10, 0.12, 0.11, 0.09, 0.10, 0.11, 0.12, 0.10))
        treat = ArmOutcomeSeries("treat", (0.04, 0.05, 0.03, 0.04, 0.05, 0.04, 0.03, 0.04))
        res = compute_welch_uplift(ctrl, treat)
        self.assertEqual(res.status_code, "OK")
        self.assertLess(res.absolute_diff, 0.0)
        self.assertTrue(res.statistically_significant)
        self.assertLess(res.ci_high, 0.0)

    def test_empty_arm_and_zero_variance_safe_status(self):
        empty_res = compute_welch_uplift(
            ArmOutcomeSeries("ctrl", ()),
            ArmOutcomeSeries("treat", (0.04, 0.05)),
        )
        self.assertEqual(empty_res.status_code, "EMPTY_ARM_GUARD")
        self.assertFalse(empty_res.statistically_significant)

        tie_res = compute_welch_uplift(
            ArmOutcomeSeries("ctrl", (0.0, 0.0, 0.0)),
            ArmOutcomeSeries("treat", (0.0, 0.0, 0.0)),
        )
        self.assertEqual(tie_res.status_code, "ZERO_VARIANCE_TIE")
        self.assertIsNone(tie_res.relative_lift)
        self.assertEqual(tie_res.welch_t_stat, 0.0)

    def test_zero_variance_step_difference(self):
        step_res = compute_welch_uplift(
            ArmOutcomeSeries("ctrl", (0.10, 0.10, 0.10)),
            ArmOutcomeSeries("treat", (0.05, 0.05, 0.05)),
        )
        self.assertEqual(step_res.status_code, "ZERO_VARIANCE_STEP")
        self.assertAlmostEqual(step_res.absolute_diff, -0.05, places=9)
        self.assertTrue(step_res.statistically_significant)

    def test_stratified_uplift_handles_mixed_and_empty_strata(self):
        strata = {
            "baroque_violin": (
                ArmOutcomeSeries("ctrl", (0.12, 0.10, 0.11)),
                ArmOutcomeSeries("treat", (0.06, 0.05, 0.04)),
            ),
            "viola_empty": (
                ArmOutcomeSeries("ctrl", ()),
                ArmOutcomeSeries("treat", (0.05,)),
            ),
        }
        report = evaluate_stratified_uplift(strata)
        self.assertEqual(report["status_code"], "OK")
        self.assertEqual(report["empty_strata_count"], 1)
        self.assertLess(report["weighted_diff"], 0.0)

    def test_summarize_series_welford_large_offset(self):
        n, mean, var = summarize_series_welford([1e7 + 1.0, 1e7 + 2.0, 1e7 + 3.0])
        self.assertEqual(n, 3)
        self.assertAlmostEqual(mean, 1e7 + 2.0, places=6)
        self.assertAlmostEqual(var, 1.0, places=9)

    def test_non_finite_outcome_raises_value_error(self):
        with self.assertRaises(ValueError):
            compute_welch_uplift(
                ArmOutcomeSeries("ctrl", (0.1, float("nan"))),
                ArmOutcomeSeries("treat", (0.1, 0.2)),
            )
        self.assertTrue(math.isfinite(summarize_series_welford((0.5,))[2]))
