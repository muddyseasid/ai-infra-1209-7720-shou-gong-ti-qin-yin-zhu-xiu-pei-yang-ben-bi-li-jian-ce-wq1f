"""Contracts for experiment registry editions, layer windows, and hash propagation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PROPAGATION_TARGETS: tuple[str, ...] = (
    "soundpost_ortho_matrix",
    "buzz_rework_breaker",
    "luthier_ab_ledger",
)


@dataclass(frozen=True)
class ArmWeightSpec:
    """Single traffic arm inside an experiment layer."""

    arm_id: str
    weight: float

    def to_dict(self) -> dict[str, Any]:
        return {"arm_id": self.arm_id, "weight": self.weight}


@dataclass(frozen=True)
class ExperimentLayerSpec:
    """Layer configuration including salt, mutex domain, priority, and half-open effective window."""

    layer_id: str
    layer_salt: str
    mutex_domain: str
    priority: int
    effective_start: int
    effective_end: int
    active: bool
    tripped: bool
    fallback_arm: str
    arms: tuple[ArmWeightSpec, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer_id": self.layer_id,
            "layer_salt": self.layer_salt,
            "mutex_domain": self.mutex_domain,
            "priority": self.priority,
            "effective_start": self.effective_start,
            "effective_end": self.effective_end,
            "active": self.active,
            "tripped": self.tripped,
            "fallback_arm": self.fallback_arm,
            "arms": [a.to_dict() for a in self.arms],
        }


@dataclass(frozen=True)
class BreakerPolicySpec:
    """Safety guardrail thresholds for 14-day buzz rework and SRM chi-square."""

    max_buzz_rework_rate: float = 0.14
    max_rework_zscore: float = 2.75
    srm_chi2_critical: float = 6.635
    min_arm_samples: int = 15

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_buzz_rework_rate": self.max_buzz_rework_rate,
            "max_rework_zscore": self.max_rework_zscore,
            "srm_chi2_critical": self.srm_chi2_critical,
            "min_arm_samples": self.min_arm_samples,
        }


@dataclass(frozen=True)
class WindowOverlapConflict:
    """Conflict marker emitted when two active layers in the same mutex domain overlap."""

    mutex_domain: str
    layer_a: str
    layer_b: str
    overlap_start: int
    overlap_end: int
    marker_code: str = "OVERLAPPING_EFFECTIVE_WINDOW"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mutex_domain": self.mutex_domain,
            "layer_a": self.layer_a,
            "layer_b": self.layer_b,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
            "marker_code": self.marker_code,
        }


@dataclass(frozen=True)
class ExperimentEdition:
    """Immutable snapshot of the active experiment registry edition."""

    registry_id: str
    revision: int
    config_hash: str
    breaker_policy: BreakerPolicySpec
    layers: tuple[ExperimentLayerSpec, ...]
    overlap_conflicts: tuple[WindowOverlapConflict, ...] = field(default_factory=tuple)
    committed_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "registry_id": self.registry_id,
            "revision": self.revision,
            "config_hash": self.config_hash,
            "breaker_policy": self.breaker_policy.to_dict(),
            "layers": [layer.to_dict() for layer in self.layers],
            "overlap_conflicts": [c.to_dict() for c in self.overlap_conflicts],
            "committed_at": self.committed_at,
        }


@dataclass(frozen=True)
class RegistryCommitReceipt:
    """Commit confirmation including invalidated route cache count and propagation targets."""

    edition: ExperimentEdition
    evicted_cache_rows: int
    propagation_targets: tuple[str, ...] = field(default_factory=lambda: PROPAGATION_TARGETS)

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition": self.edition.to_dict(),
            "evicted_cache_rows": self.evicted_cache_rows,
            "propagation_targets": list(self.propagation_targets),
        }
