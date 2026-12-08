"""Adaptive noise-suppression scale adjudication with reviewable evidence.

The system must choose how hard to suppress buzz noise instead of hard-coding
one denoiser:

* isolated burst pops (爆音/毛刺) are best removed by heavier suppression,
  which prevents false breaker stops;
* a sustained gradual buzz tide (换季干燥, seasonal dryness) must survive, so
  the scale stays light and trend-preserving.

Every adjudication emits the classified pattern metrics, triggered rule,
thresholds, a fingerprint of the input series, and a ``basis_hash`` so a
reviewer can recompute and audit the decision.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from violin_luthier_ab.adaptive_noise_policy.contracts import (
    NOISE_SCALE_ORDER,
    PATTERN_BURST,
    PATTERN_GRADUAL,
    PATTERN_INSUFFICIENT,
    PATTERN_MIXED,
    PATTERN_STABLE,
    RULE_BURST_HEAVY,
    RULE_GRADUAL_LIGHT,
    RULE_MIXED_MEDIUM,
    RULE_QUIET_OFF,
    SCALE_HEAVY,
    SCALE_LIGHT,
    SCALE_MEDIUM,
    SCALE_OFF,
    NoiseBasisEntry,
    NoisePatternReport,
    NoiseSuppressionDecision,
    SuppressionTrace,
)

DEFAULT_NOISE_POLICY_CFG: dict[str, Any] = {
    "burst_robust_z": 6.0,
    "burst_min_abs_deviation": 0.10,
    "transience_return_ratio": 0.55,
    "gradual_norm_drift_min": 1.2,
    "gradual_half_mean_ratio": 0.15,
    "gradual_rising_step_fraction": 0.6,
    "min_pattern_points": 5,
    "scales": {
        SCALE_OFF: {"window": 1, "clip_robust_z": None, "smoother": "identity"},
        SCALE_LIGHT: {"window": 3, "clip_robust_z": None, "smoother": "centered_moving_average"},
        SCALE_MEDIUM: {"window": 5, "clip_robust_z": 6.0, "smoother": "winsorized_moving_average"},
        SCALE_HEAVY: {"window": 5, "clip_robust_z": 4.0, "smoother": "winsorized_moving_average"},
    },
}


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return float(ordered[mid])
    return 0.5 * (float(ordered[mid - 1]) + float(ordered[mid]))


def _finite_series(values: Sequence[float]) -> list[float]:
    out: list[float] = []
    for raw in values:
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"non-finite noise-policy value: {raw!r}")
        out.append(val)
    return out


def series_fingerprint(values: Sequence[float]) -> str:
    """Stable SHA-256 fingerprint of the exact input series."""
    blob = json.dumps([float(v) for v in values], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _percentile(sorted_values: Sequence[float], p: float) -> float:
    """Linear-interpolated percentile on an already sorted sequence."""
    if not sorted_values:
        return 0.0
    pos = (len(sorted_values) - 1) * p
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_values[lo])
    return float(sorted_values[lo] * (hi - pos) + sorted_values[hi] * (pos - lo))


def robust_scale(values: Sequence[float], median: float | None = None) -> tuple[float, float]:
    """Robust dispersion scale (1.4826*MAD) with IQR/absolute floors.

    The floor avoids a zero scale on near-constant series while staying
    outlier-resistant: unlike mean absolute deviation it is not inflated by
    the very spikes being detected.
    """
    med = _median(values) if median is None else median
    abs_dev = [abs(v - med) for v in values]
    mad = _median(abs_dev)
    mad_scale = 1.4826 * mad
    ordered = sorted(values)
    iqr_scale = 0.7413 * (_percentile(ordered, 0.75) - _percentile(ordered, 0.25))
    floor = 1e-12 * max(1.0, abs(float(med)))
    return max(mad_scale, iqr_scale, floor), float(mad)


def _transient_spike_indices(
    values: Sequence[float],
    robust_z_threshold: float,
    min_abs_deviation: float,
    return_ratio: float,
) -> tuple[list[int], float, float]:
    med = _median(values)
    scale, _ = robust_scale(values, med)
    indices: list[int] = []
    peak_score = 0.0
    n = len(values)
    for i, value in enumerate(values):
        dev = abs(value - med)
        rz = 0.6745 * dev / scale if scale > 0 else 0.0
        if dev < min_abs_deviation or rz < robust_z_threshold:
            continue
        transient = True
        if 0 < i < n - 1:
            neighbour_span = abs(values[i - 1] - values[i + 1])
            if neighbour_span > return_ratio * dev:
                transient = False
        elif n >= 4:
            neighbour = values[i - 1] if i == n - 1 else values[i + 1]
            if abs(neighbour - med) > return_ratio * dev:
                transient = False
        if transient:
            indices.append(i)
            peak_score = max(peak_score, rz)
    return indices, peak_score, med


def _theil_sen_slope(values: Sequence[float]) -> float:
    """Median of all pairwise slopes — robust to a handful of isolated spikes."""
    n = len(values)
    slopes: list[float] = []
    for i in range(n):
        vi = values[i]
        for j in range(i + 1, n):
            slopes.append((float(values[j]) - vi) / (j - i))
    slopes.sort()
    m = len(slopes)
    if m == 0:
        return 0.0
    mid = m // 2
    if m % 2:
        return float(slopes[mid])
    return 0.5 * (float(slopes[mid - 1]) + float(slopes[mid]))


def classify_noise_pattern(
    values: Sequence[float],
    cfg: Mapping[str, Any] | None = None,
) -> NoisePatternReport:
    """Classify a buzz-rate/count series as stable, burst, gradual, or mixed."""
    params = dict(DEFAULT_NOISE_POLICY_CFG)
    if cfg:
        params.update({k: v for k, v in cfg.items() if k != "scales" and v is not None})
    series = _finite_series(values)
    n = len(series)
    if n == 0:
        raise ValueError("classify_noise_pattern requires a non-empty series")

    med = _median(series)
    scale, mad = robust_scale(series, med)
    mean = sum(series) / n
    variance = sum((v - mean) ** 2 for v in series) / n
    std = math.sqrt(max(0.0, variance))

    spike_indices, burst_score, _ = _transient_spike_indices(
        series,
        float(params["burst_robust_z"]),
        float(params["burst_min_abs_deviation"]),
        float(params["transience_return_ratio"]),
    )
    burst_detected = bool(spike_indices)
    if spike_indices:
        peak_i = max(spike_indices, key=lambda i: abs(series[i] - med))
        burst_peak = float(series[peak_i])
    else:
        burst_peak = float(med)

    xm = (n - 1) / 2.0
    denom = sum((i - xm) ** 2 for i in range(n))
    slope = sum((i - xm) * (v - mean) for i, v in enumerate(series)) / denom if denom > 0 else 0.0
    drift = slope * (n - 1)
    # Robust trend strength: Theil-Sen drift over the MAD/IQR robust scale, so
    # one hard burst cannot hide a seasonal gradual tide.
    theil_slope = _theil_sen_slope(series)
    norm_drift = theil_slope * (n - 1) / (scale + 1e-12)
    ols_norm_drift = drift / (std + 1e-12)

    half = n // 2
    first_part = series[:half] if half else series
    second_part = series[n - half:] if half else series
    first_mean = sum(first_part) / len(first_part)
    second_mean = sum(second_part) / len(second_part)
    half_ratio = (second_mean - first_mean) / (abs(first_mean) + 1e-12)
    # Robust half-center comparison: an isolated burst inside one half must not
    # mask a genuine gradual tide (seasonal dryness).
    first_median = _median(first_part)
    second_median = _median(second_part)
    half_median_ratio = (second_median - first_median) / (abs(first_median) + 1e-12)
    rising_steps = sum(1 for i in range(n - 1) if series[i + 1] > series[i])
    rising_fraction = rising_steps / max(1, n - 1)

    gradual = (
        n >= int(params["min_pattern_points"])
        and theil_slope > 0.0
        and norm_drift >= float(params["gradual_norm_drift_min"])
        and half_median_ratio >= float(params["gradual_half_mean_ratio"])
        and rising_fraction >= float(params["gradual_rising_step_fraction"])
    )

    if n < int(params["min_pattern_points"]):
        pattern_code = PATTERN_INSUFFICIENT
    elif burst_detected and gradual:
        pattern_code = PATTERN_MIXED
    elif burst_detected:
        pattern_code = PATTERN_BURST
    elif gradual:
        pattern_code = PATTERN_GRADUAL
    else:
        pattern_code = PATTERN_STABLE

    metrics = {
        "mad": mad,
        "robust_scale": scale,
        "std": std,
        "burst_count": float(len(spike_indices)),
        "burst_score": burst_score,
        "norm_drift": norm_drift,
        "ols_norm_drift": ols_norm_drift,
        "theil_sen_slope": theil_slope,
        "half_mean_ratio": half_ratio,
        "half_median_ratio": half_median_ratio,
        "rising_step_fraction": rising_fraction,
    }
    return NoisePatternReport(
        sample_count=n,
        median=med,
        robust_scale=scale,
        burst_detected=burst_detected,
        burst_count=len(spike_indices),
        burst_indices=tuple(spike_indices),
        burst_peak=float(burst_peak),
        burst_score=float(burst_score),
        gradual_tide_detected=bool(gradual),
        trend_slope_per_step=float(slope),
        trend_drift=float(drift),
        norm_drift=float(norm_drift),
        first_half_mean=float(first_mean),
        second_half_mean=float(second_mean),
        half_mean_ratio=float(half_ratio),
        rising_step_fraction=float(rising_fraction),
        pattern_code=pattern_code,
        metrics=metrics,
    )


def _scale_params(scale_code: str, cfg: Mapping[str, Any] | None) -> dict[str, Any]:
    merged_scales = dict(DEFAULT_NOISE_POLICY_CFG["scales"])
    if cfg and isinstance(cfg.get("scales"), Mapping):
        for code, params in cfg["scales"].items():
            if isinstance(params, Mapping):
                merged_scales[code] = {**DEFAULT_NOISE_POLICY_CFG["scales"].get(code, {}), **dict(params)}
    if scale_code not in merged_scales:
        raise ValueError(f"unknown noise suppression scale: {scale_code}")
    return dict(merged_scales[scale_code])


def adjudicate_noise_suppression(
    values_or_pattern: Sequence[float] | NoisePatternReport,
    cfg: Mapping[str, Any] | None = None,
    arm_id: str = "treatment",
) -> NoiseSuppressionDecision:
    """System-determined suppression scale with deterministic rule arbitration."""
    if isinstance(values_or_pattern, NoisePatternReport):
        pattern = values_or_pattern
        fingerprint = ""
    else:
        series = _finite_series(values_or_pattern)
        pattern = classify_noise_pattern(series, cfg)
        fingerprint = series_fingerprint(series)

    code = pattern.pattern_code
    if code == PATTERN_MIXED:
        scale_code, rule_id, rationale = (
            SCALE_MEDIUM,
            RULE_MIXED_MEDIUM,
            "同时检出孤立爆音毛刺与换季干燥渐进杂音潮：裁定中等抑噪，"
            "仅稳健截除极端毛刺并以窄窗平滑，保留渐进趋势，避免重手抹平杂音潮。",
        )
    elif code == PATTERN_GRADUAL:
        scale_code, rule_id, rationale = (
            SCALE_LIGHT,
            RULE_GRADUAL_LIGHT,
            "检出换季干燥导致的渐进杂音潮（趋势斜率与后半段抬升均超阈值）："
            "裁定轻量趋势保持型抑噪（3 点居中平滑、不截尾），确保渐进杂音潮仍能进入熔断判定。",
        )
    elif code == PATTERN_BURST:
        scale_code, rule_id, rationale = (
            SCALE_HEAVY,
            RULE_BURST_HEAVY,
            "仅检出突发爆音/毛刺而无渐进趋势：裁定重手抑噪（稳健截尾+5 点平滑），"
            "抑制单点爆音，避免爆音造成的误停；原始序列与裁定依据留档复查。",
        )
    else:
        scale_code, rule_id, rationale = (
            SCALE_OFF,
            RULE_QUIET_OFF,
            "序列平稳或样本不足，未检出爆音也未检出渐进杂音潮：裁定不额外抑噪，"
            "保持原始计数进入判定，避免过度平滑掩盖真实返修波动。",
        )

    params = _scale_params(scale_code, cfg)
    window = int(params.get("window", 1))
    clip_z = params.get("clip_robust_z")
    clip_z = None if clip_z is None else float(clip_z)

    basis = (
        NoiseBasisEntry(
            rule_id=rule_id,
            metric="pattern_code",
            observed=code,
            threshold="BURST|GRADUAL|MIXED|STABLE",
            detail="确定性模式分类结果，按 (-priority 语义) 规则序仲裁",
        ),
        NoiseBasisEntry(
            rule_id=RULE_BURST_HEAVY,
            metric="burst_robust_z_max",
            observed=round(pattern.burst_score, 6),
            threshold=float((cfg or DEFAULT_NOISE_POLICY_CFG).get("burst_robust_z", 6.0)) if cfg else 6.0,
            detail=f"burst_count={pattern.burst_count}, indices={list(pattern.burst_indices)}",
        ),
        NoiseBasisEntry(
            rule_id=RULE_GRADUAL_LIGHT,
            metric="norm_drift",
            observed=round(pattern.norm_drift, 6),
            threshold=float((cfg or DEFAULT_NOISE_POLICY_CFG).get("gradual_norm_drift_min", 1.2)) if cfg else 1.2,
            detail=(
                f"slope={pattern.trend_slope_per_step:.6f}, "
                f"half_median_ratio={pattern.metrics.get('half_median_ratio', pattern.half_mean_ratio):.6f}, "
                f"rising_fraction={pattern.rising_step_fraction:.6f}"
            ),
        ),
        NoiseBasisEntry(
            rule_id=rule_id,
            metric="suppression_scale",
            observed=scale_code,
            threshold=f"window={window}, clip_robust_z={clip_z}",
            detail=rationale,
        ),
    )

    basis_canonical = {
        "arm_id": arm_id,
        "scale_code": scale_code,
        "rule_id": rule_id,
        "pattern_code": code,
        "pattern_metrics": pattern.metrics,
        "thresholds": {
            "burst_robust_z": float((cfg or DEFAULT_NOISE_POLICY_CFG).get("burst_robust_z", 6.0)),
            "gradual_norm_drift_min": float(
                (cfg or DEFAULT_NOISE_POLICY_CFG).get("gradual_norm_drift_min", 1.2)
            ),
            "gradual_half_mean_ratio": float(
                (cfg or DEFAULT_NOISE_POLICY_CFG).get("gradual_half_mean_ratio", 0.15)
            ),
            "gradual_rising_step_fraction": float(
                (cfg or DEFAULT_NOISE_POLICY_CFG).get("gradual_rising_step_fraction", 0.6)
            ),
        },
        "window": window,
        "clip_robust_z": clip_z,
        "input_fingerprint": fingerprint,
    }
    basis_hash = hashlib.sha256(
        json.dumps(basis_canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]

    return NoiseSuppressionDecision(
        arm_id=str(arm_id),
        scale_code=scale_code,
        scale_rank=NOISE_SCALE_ORDER.index(scale_code),
        smoother=str(params.get("smoother", "centered_moving_average")),
        smooth_window=window,
        clip_robust_z=clip_z,
        pattern=pattern,
        decision_rule_id=rule_id,
        basis=basis,
        rationale_zh=rationale,
        input_fingerprint=fingerprint,
        basis_hash=basis_hash,
    )


def apply_noise_suppression(
    values: Sequence[float],
    decision: NoiseSuppressionDecision | str,
    cfg: Mapping[str, Any] | None = None,
) -> SuppressionTrace:
    """Apply an adjudicated scale (winsorization then centered moving average)."""
    series = _finite_series(values)
    if isinstance(decision, str):
        decision = adjudicate_noise_suppression(series, cfg=cfg, arm_id="apply")
    window = max(1, int(decision.smooth_window))
    if window % 2 == 0:
        window += 1
    clip_z = decision.clip_robust_z

    working = list(series)
    clipped: list[int] = []
    if clip_z is not None and clip_z > 0:
        med = _median(working)
        scale, _ = robust_scale(working, med)
        lo = med - clip_z * scale
        hi = med + clip_z * scale
        for i, v in enumerate(working):
            if v < lo:
                working[i] = lo
                clipped.append(i)
            elif v > hi:
                working[i] = hi
                clipped.append(i)

    if window > 1 and len(working) >= 2:
        radius = window // 2
        smoothed: list[float] = []
        n = len(working)
        for i in range(n):
            lo = max(0, i - radius)
            hi = min(n, i + radius + 1)
            smoothed.append(sum(working[lo:hi]) / (hi - lo))
        working = smoothed

    return SuppressionTrace(
        cleaned=tuple(working),
        clipped_indices=tuple(clipped),
        window=window,
        clip_robust_z=clip_z,
        mean_before=sum(series) / len(series),
        mean_after=sum(working) / len(working),
    )


__all__ = [
    "DEFAULT_NOISE_POLICY_CFG",
    "NOISE_SCALE_ORDER",
    "PATTERN_BURST",
    "PATTERN_GRADUAL",
    "PATTERN_INSUFFICIENT",
    "PATTERN_MIXED",
    "PATTERN_STABLE",
    "RULE_BURST_HEAVY",
    "RULE_GRADUAL_LIGHT",
    "RULE_MIXED_MEDIUM",
    "RULE_QUIET_OFF",
    "SCALE_HEAVY",
    "SCALE_LIGHT",
    "SCALE_MEDIUM",
    "SCALE_OFF",
    "NoiseBasisEntry",
    "NoisePatternReport",
    "NoiseSuppressionDecision",
    "SuppressionTrace",
    "adjudicate_noise_suppression",
    "apply_noise_suppression",
    "classify_noise_pattern",
    "series_fingerprint",
]
