"""Contracts for buzz rework circuit-breaker rules and rollback decisions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BreakerRuleSpec:
    """Priority-ordered safety rule governing automatic circuit breaking."""

    rule_id: str
    priority: int
    metric_name: str
    action: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "priority": self.priority,
            "metric_name": self.metric_name,
            "action": self.action,
        }


DEFAULT_BREAKER_RULES: tuple[BreakerRuleSpec, ...] = (
    BreakerRuleSpec("CRITICAL_REWORK_RATE_BREACH", 300, "treatment_rework_rate", "TRIP_FALLBACK"),
    BreakerRuleSpec("SRM_CHI2_BREACH", 200, "srm_chi2", "TRIP_FALLBACK"),
    BreakerRuleSpec("REWORK_ZSCORE_SPIKE", 100, "rework_zscore", "TRIP_FALLBACK"),
)


@dataclass(frozen=True)
class BreakerRuleHit:
    """Single tripped safety rule with observed value and threshold."""

    rule_id: str
    priority: int
    observed_value: float
    threshold_value: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "priority": self.priority,
            "observed_value": round(self.observed_value, 6),
            "threshold_value": round(self.threshold_value, 6),
        }


@dataclass(frozen=True)
class BreakerDecision:
    """Circuit-breaker evaluation decision and optional registry rollback hash."""

    layer_id: str
    evaluated_config_hash: str
    tripped: bool
    winning_rule: str
    status_code: str
    matched_rules: tuple[BreakerRuleHit, ...] = field(default_factory=tuple)
    new_config_hash: str | None = None
    new_revision: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer_id": self.layer_id,
            "evaluated_config_hash": self.evaluated_config_hash,
            "tripped": self.tripped,
            "winning_rule": self.winning_rule,
            "status_code": self.status_code,
            "matched_rules": [m.to_dict() for m in self.matched_rules],
            "new_config_hash": self.new_config_hash,
            "new_revision": self.new_revision,
        }
