"""Welch treatment-vs-control uplift computation with zero-variance and empty-arm guards."""

from __future__ import annotations

import math
from typing import Sequence

from violin_luthier_ab.strings_uplift_eval.contracts import (
    ArmOutcomeSeries,
    UpliftEvaluationResult,
)


def summarize_series_welford(values: Sequence[float]) -> tuple[int, float, float]:
    """Return (count, mean, sample_variance) via Welford single-pass reduction."""
    n = len(values)
    if n == 0:
        return 0, 0.0, 0.0
    mean = 0.0
    m2 = 0.0
    for idx, raw in enumerate(values, start=1):
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"non-finite outcome value: {raw!r}")
        delta = val - mean
        mean += delta / idx
        m2 += delta * (val - mean)
    sample_var = (m2 / (n - 1)) if n > 1 else 0.0
    return n, mean, max(0.0, sample_var)


def compute_welch_uplift(
    control: ArmOutcomeSeries,
    treatment: ArmOutcomeSeries,
    z_critical: float = 1.96,
    eps: float = 1e-12,
) -> UpliftEvaluationResult:
    """Compute uplift and Welch 95% confidence interval with explicit empty/zero-var semantics."""
    n_c, mean_c, var_c = summarize_series_welford(control.values)
    n_t, mean_t, var_t = summarize_series_welford(treatment.values)

    if n_c == 0 or n_t == 0:
        return UpliftEvaluationResult(
            control_arm=control.arm_id,
            treatment_arm=treatment.arm_id,
            control_n=n_c,
            treatment_n=n_t,
            control_mean=mean_c,
            treatment_mean=mean_t,
            absolute_diff=0.0,
            relative_lift=None,
            welch_t_stat=0.0,
            ci_low=0.0,
            ci_high=0.0,
            statistically_significant=False,
            status_code="EMPTY_ARM_GUARD",
        )

    diff = mean_t - mean_c
    rel_lift = None if abs(mean_c) <= eps else (diff / mean_c)
    se_sq = (var_c / n_c) + (var_t / n_t)

    if se_sq <= eps:
        status = "ZERO_VARIANCE_TIE" if abs(diff) <= eps else "ZERO_VARIANCE_STEP"
        return UpliftEvaluationResult(
            control_arm=control.arm_id,
            treatment_arm=treatment.arm_id,
            control_n=n_c,
            treatment_n=n_t,
            control_mean=mean_c,
            treatment_mean=mean_t,
            absolute_diff=diff,
            relative_lift=rel_lift,
            welch_t_stat=0.0,
            ci_low=diff,
            ci_high=diff,
            statistically_significant=(abs(diff) > eps),
            status_code=status,
        )

    se = math.sqrt(se_sq)
    t_stat = diff / se
    ci_low = diff - z_critical * se
    ci_high = diff + z_critical * se
    significant = (ci_low > 0.0) or (ci_high < 0.0)

    return UpliftEvaluationResult(
        control_arm=control.arm_id,
        treatment_arm=treatment.arm_id,
        control_n=n_c,
        treatment_n=n_t,
        control_mean=mean_c,
        treatment_mean=mean_t,
        absolute_diff=diff,
        relative_lift=rel_lift,
        welch_t_stat=t_stat,
        ci_low=ci_low,
        ci_high=ci_high,
        statistically_significant=significant,
        status_code="OK",
    )


def evaluate_stratified_uplift(
    strata_pairs: dict[str, tuple[ArmOutcomeSeries, ArmOutcomeSeries]],
    z_critical: float = 1.96,
    eps: float = 1e-12,
) -> dict[str, object]:
    """Compute uplift per stratum and sample-weighted overall difference across strata."""
    if not strata_pairs:
        return {"status_code": "EMPTY_STRATA", "weighted_diff": 0.0, "strata": {}}

    per_stratum: dict[str, dict[str, object]] = {}
    total_weight = 0
    weighted_diff_sum = 0.0
    empty_strata = 0

    for stratum_name in sorted(strata_pairs):
        ctrl, treat = strata_pairs[stratum_name]
        res = compute_welch_uplift(ctrl, treat, z_critical=z_critical, eps=eps)
        per_stratum[stratum_name] = res.to_dict()
        if res.status_code == "EMPTY_ARM_GUARD":
            empty_strata += 1
        else:
            stratum_n = res.control_n + res.treatment_n
            total_weight += stratum_n
            weighted_diff_sum += stratum_n * res.absolute_diff

    if total_weight == 0:
        return {
            "status_code": "EMPTY_ARM_GUARD",
            "weighted_diff": 0.0,
            "empty_strata_count": empty_strata,
            "strata": per_stratum,
        }
    return {
        "status_code": "OK",
        "weighted_diff": round(weighted_diff_sum / total_weight, 6),
        "empty_strata_count": empty_strata,
        "strata": per_stratum,
    }
