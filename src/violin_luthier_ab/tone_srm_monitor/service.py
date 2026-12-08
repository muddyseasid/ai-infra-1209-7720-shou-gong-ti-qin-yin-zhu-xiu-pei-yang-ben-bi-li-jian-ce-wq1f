"""Pearson chi-square SRM test and single-pass Welford buzz-rework monitor."""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from violin_luthier_ab.tone_srm_monitor.contracts import (
    BuzzWelfordStats,
    SrmCheckOutcome,
    ToneTelemetryReport,
)


def welford_buzz_stats(values: Sequence[float], eps: float = 1e-8) -> BuzzWelfordStats:
    """Compute stable mean and variance in one pass with eps inside sqrt(var + eps)."""
    if eps <= 0.0:
        raise ValueError("eps must be strictly positive")
    if not values:
        return BuzzWelfordStats(
            sample_count=0,
            mean=0.0,
            variance=0.0,
            std_safe=math.sqrt(eps),
            zero_variance=True,
        )

    mean = 0.0
    m2 = 0.0
    n = 0
    for raw in values:
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"non-finite buzz telemetry value: {raw!r}")
        n += 1
        delta = val - mean
        mean += delta / n
        m2 += delta * (val - mean)

    var = max(0.0, m2 / n)
    std_safe = math.sqrt(var + eps)
    return BuzzWelfordStats(
        sample_count=n,
        mean=mean,
        variance=var,
        std_safe=std_safe,
        zero_variance=(var <= 1e-12),
    )


def compute_srm_chi_square(
    observed_counts: Mapping[str, int],
    expected_weights: Mapping[str, float],
    chi2_critical: float = 6.635,
) -> SrmCheckOutcome:
    """Compute Pearson chi-square SRM test with zero-division guard for empty buckets."""
    cleaned_exp = {str(k): max(0.0, float(v)) for k, v in expected_weights.items() if float(v) > 0.0}
    cleaned_obs = {str(k): max(0, int(observed_counts.get(k, 0))) for k in cleaned_exp}
    total = sum(cleaned_obs.values())

    if not cleaned_exp or total <= 0:
        return SrmCheckOutcome(
            total_observed=0,
            chi2_statistic=0.0,
            chi2_critical=chi2_critical,
            srm_detected=False,
            expected_counts={k: 0.0 for k in cleaned_exp},
            observed_counts=cleaned_obs,
            status_code="EMPTY_BUCKET_GUARD",
        )

    weight_sum = sum(cleaned_exp.values())
    expected_counts: dict[str, float] = {}
    chi2 = 0.0
    for arm_id, weight in cleaned_exp.items():
        exp_val = total * (weight / weight_sum)
        expected_counts[arm_id] = exp_val
        if exp_val > 0.0:
            diff = cleaned_obs[arm_id] - exp_val
            chi2 += (diff * diff) / exp_val

    return SrmCheckOutcome(
        total_observed=total,
        chi2_statistic=chi2,
        chi2_critical=chi2_critical,
        srm_detected=(chi2 > chi2_critical),
        expected_counts=expected_counts,
        observed_counts=cleaned_obs,
        status_code="SRM_DETECTED" if chi2 > chi2_critical else "OK",
    )


def analyze_tone_telemetry(
    layer_id: str,
    control_arm: str,
    treatment_arm: str,
    observed_counts: Mapping[str, int],
    expected_weights: Mapping[str, float],
    control_buzz_rates: Sequence[float],
    treatment_buzz_rates: Sequence[float],
    chi2_critical: float = 6.635,
    eps: float = 1e-8,
    raw_treatment_rework_rate: float | None = None,
) -> ToneTelemetryReport:
    """Analyze SRM chi-square and 14-day buzz-rework z-score across control and treatment arms."""
    srm = compute_srm_chi_square(observed_counts, expected_weights, chi2_critical=chi2_critical)
    ctrl_stats = welford_buzz_stats(control_buzz_rates, eps=eps)
    treat_stats = welford_buzz_stats(treatment_buzz_rates, eps=eps)

    if ctrl_stats.sample_count == 0 or treat_stats.sample_count == 0:
        return ToneTelemetryReport(
            layer_id=layer_id,
            control_arm=control_arm,
            treatment_arm=treatment_arm,
            srm=srm,
            control_stats=ctrl_stats,
            treatment_stats=treat_stats,
            rework_zscore=0.0,
            treatment_rework_rate=0.0 if raw_treatment_rework_rate is None else float(raw_treatment_rework_rate),
            status_code="EMPTY_BUCKET_GUARD",
        )

    pooled_se = math.sqrt(
        (ctrl_stats.variance / ctrl_stats.sample_count)
        + (treat_stats.variance / treat_stats.sample_count)
        + eps
    )
    zscore = (treat_stats.mean - ctrl_stats.mean) / pooled_se
    eff_rate = treat_stats.mean if raw_treatment_rework_rate is None else float(raw_treatment_rework_rate)

    status = "SRM_ALERT" if srm.srm_detected else "OK"
    return ToneTelemetryReport(
        layer_id=layer_id,
        control_arm=control_arm,
        treatment_arm=treatment_arm,
        srm=srm,
        control_stats=ctrl_stats,
        treatment_stats=treat_stats,
        rework_zscore=zscore,
        treatment_rework_rate=eff_rate,
        status_code=status,
    )
