"""Contracts for system-adjudicated noise-suppression scale and review basis."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCALE_OFF = "OFF"
SCALE_LIGHT = "LIGHT"
SCALE_MEDIUM = "MEDIUM"
SCALE_HEAVY = "HEAVY"
NOISE_SCALE_ORDER: tuple[str, ...] = (SCALE_OFF, SCALE_LIGHT, SCALE_MEDIUM, SCALE_HEAVY)

PATTERN_STABLE = "STABLE"
PATTERN_BURST = "BURST_DOMINANT"
PATTERN_GRADUAL = "GRADUAL_TIDE"
PATTERN_MIXED = "MIXED_BURST_AND_GRADUAL"
PATTERN_INSUFFICIENT = "INSUFFICIENT_SAMPLES"

RULE_QUIET_OFF = "NOISE_SCALE_QUIET_OFF"
RULE_GRADUAL_LIGHT = "NOISE_SCALE_GRADUAL_TIDE_LIGHT"
RULE_BURST_HEAVY = "NOISE_SCALE_BURST_HEAVY"
RULE_MIXED_MEDIUM = "NOISE_SCALE_MIXED_TREND_PRESERVING"


@dataclass(frozen=True)
class NoisePatternReport:
    """Signal-pattern classification separating burst pops from gradual drift."""

    sample_count: int
    median: float
    robust_scale: float
    burst_detected: bool
    burst_count: int
    burst_indices: tuple[int, ...]
    burst_peak: float
    burst_score: float
    gradual_tide_detected: bool
    trend_slope_per_step: float
    trend_drift: float
    norm_drift: float
    first_half_mean: float
    second_half_mean: float
    half_mean_ratio: float
    rising_step_fraction: float
    pattern_code: str
    metrics: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_count": self.sample_count,
            "pattern_code": self.pattern_code,
            "burst_detected": self.burst_detected,
            "burst_count": self.burst_count,
            "burst_indices": list(self.burst_indices),
            "burst_peak": round(self.burst_peak, 9),
            "burst_score": round(self.burst_score, 6),
            "gradual_tide_detected": self.gradual_tide_detected,
            "trend_slope_per_step": round(self.trend_slope_per_step, 9),
            "trend_drift": round(self.trend_drift, 9),
            "norm_drift": round(self.norm_drift, 6),
            "first_half_mean": round(self.first_half_mean, 9),
            "second_half_mean": round(self.second_half_mean, 9),
            "half_mean_ratio": round(self.half_mean_ratio, 6),
            "rising_step_fraction": round(self.rising_step_fraction, 6),
            "median": round(self.median, 9),
            "robust_scale": round(self.robust_scale, 9),
            "metrics": {k: round(v, 9) for k, v in self.metrics.items()},
        }


@dataclass(frozen=True)
class NoiseBasisEntry:
    """One reviewable rule/metric observation supporting the scale adjudication."""

    rule_id: str
    metric: str
    observed: float | str | bool
    threshold: float | str | None
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "metric": self.metric,
            "observed": self.observed,
            "threshold": self.threshold,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class NoiseSuppressionDecision:
    """System-adjudicated suppression scale plus hash-backed review basis."""

    arm_id: str
    scale_code: str
    scale_rank: int
    smoother: str
    smooth_window: int
    clip_robust_z: float | None
    pattern: NoisePatternReport
    decision_rule_id: str
    basis: tuple[NoiseBasisEntry, ...]
    rationale_zh: str
    input_fingerprint: str
    basis_hash: str
    reviewable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm_id": self.arm_id,
            "scale_code": self.scale_code,
            "scale_rank": self.scale_rank,
            "smoother": self.smoother,
            "smooth_window": self.smooth_window,
            "clip_robust_z": self.clip_robust_z,
            "decision_rule_id": self.decision_rule_id,
            "rationale_zh": self.rationale_zh,
            "input_fingerprint": self.input_fingerprint,
            "basis_hash": self.basis_hash,
            "reviewable": self.reviewable,
            "pattern": self.pattern.to_dict(),
            "basis": [b.to_dict() for b in self.basis],
        }


@dataclass(frozen=True)
class SuppressionTrace:
    """Result of applying an adjudicated scale to a series."""

    cleaned: tuple[float, ...]
    clipped_indices: tuple[int, ...]
    window: int
    clip_robust_z: float | None
    mean_before: float
    mean_after: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "cleaned": [round(v, 9) for v in self.cleaned],
            "clipped_indices": list(self.clipped_indices),
            "window": self.window,
            "clip_robust_z": self.clip_robust_z,
            "mean_before": round(self.mean_before, 9),
            "mean_after": round(self.mean_after, 9),
        }
