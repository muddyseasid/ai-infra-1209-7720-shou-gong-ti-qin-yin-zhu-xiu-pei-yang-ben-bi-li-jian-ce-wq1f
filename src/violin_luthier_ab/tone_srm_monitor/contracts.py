"""Contracts for Sample Ratio Mismatch detection and Welford buzz-rework statistics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BuzzWelfordStats:
    """Single-pass Welford summary for 14-day buzz-rework rate observations."""

    sample_count: int
    mean: float
    variance: float
    std_safe: float
    zero_variance: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_count": self.sample_count,
            "mean": round(self.mean, 10),
            "variance": round(self.variance, 12),
            "std_safe": round(self.std_safe, 10),
            "zero_variance": self.zero_variance,
        }


@dataclass(frozen=True)
class SrmCheckOutcome:
    """Pearson chi-square Sample Ratio Mismatch diagnostic result."""

    total_observed: int
    chi2_statistic: float
    chi2_critical: float
    srm_detected: bool
    expected_counts: dict[str, float]
    observed_counts: dict[str, int]
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_observed": self.total_observed,
            "chi2_statistic": round(self.chi2_statistic, 6),
            "chi2_critical": self.chi2_critical,
            "srm_detected": self.srm_detected,
            "expected_counts": {k: round(v, 4) for k, v in self.expected_counts.items()},
            "observed_counts": dict(self.observed_counts),
            "status_code": self.status_code,
        }


@dataclass(frozen=True)
class ToneTelemetryReport:
    """Combined SRM and Welford buzz-rework comparison between control and treatment arms."""

    layer_id: str
    control_arm: str
    treatment_arm: str
    srm: SrmCheckOutcome
    control_stats: BuzzWelfordStats
    treatment_stats: BuzzWelfordStats
    rework_zscore: float
    treatment_rework_rate: float
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer_id": self.layer_id,
            "control_arm": self.control_arm,
            "treatment_arm": self.treatment_arm,
            "srm": self.srm.to_dict(),
            "control_stats": self.control_stats.to_dict(),
            "treatment_stats": self.treatment_stats.to_dict(),
            "rework_zscore": round(self.rework_zscore, 6),
            "treatment_rework_rate": round(self.treatment_rework_rate, 6),
            "status_code": self.status_code,
        }
