"""Contracts for luthier experiment uplift and Welch interval evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ArmOutcomeSeries:
    """Observed scalar outcomes (e.g. post-repair tone stability or rework indicator) for one arm."""

    arm_id: str
    values: tuple[float, ...]


@dataclass(frozen=True)
class UpliftEvaluationResult:
    """Statistical uplift summary comparing treatment against control."""

    control_arm: str
    treatment_arm: str
    control_n: int
    treatment_n: int
    control_mean: float
    treatment_mean: float
    absolute_diff: float
    relative_lift: float | None
    welch_t_stat: float
    ci_low: float
    ci_high: float
    statistically_significant: bool
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "control_arm": self.control_arm,
            "treatment_arm": self.treatment_arm,
            "control_n": self.control_n,
            "treatment_n": self.treatment_n,
            "control_mean": round(self.control_mean, 6),
            "treatment_mean": round(self.treatment_mean, 6),
            "absolute_diff": round(self.absolute_diff, 6),
            "relative_lift": None if self.relative_lift is None else round(self.relative_lift, 6),
            "welch_t_stat": round(self.welch_t_stat, 6),
            "ci_low": round(self.ci_low, 6),
            "ci_high": round(self.ci_high, 6),
            "statistically_significant": self.statistically_significant,
            "status_code": self.status_code,
        }
