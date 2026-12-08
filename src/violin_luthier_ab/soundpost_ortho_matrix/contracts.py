"""Contracts for orthogonal layer assignment and mutex domain arbitration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class LayerBucketDecision:
    """Deterministic traffic bucket assignment for a ticket on one experiment layer."""

    ticket_id: str
    layer_id: str
    mutex_domain: str
    assigned_arm: str
    bucket_slot: int
    tripped_fallback: bool
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "layer_id": self.layer_id,
            "mutex_domain": self.mutex_domain,
            "assigned_arm": self.assigned_arm,
            "bucket_slot": self.bucket_slot,
            "tripped_fallback": self.tripped_fallback,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class MutexCollisionRecord:
    """Audit record produced when multiple layers contend in the same mutex domain."""

    mutex_domain: str
    winning_layer: str
    winning_priority: int
    suppressed_layers: tuple[str, ...]
    marker_code: str = "MUTEX_ARBITRATED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mutex_domain": self.mutex_domain,
            "winning_layer": self.winning_layer,
            "winning_priority": self.winning_priority,
            "suppressed_layers": list(self.suppressed_layers),
            "marker_code": self.marker_code,
        }


@dataclass(frozen=True)
class OrthoMatrixOutcome:
    """Batch assignment outcome across orthogonal layers tied to registry config_hash."""

    batch_id: str
    config_hash: str
    revision: int
    decisions: tuple[LayerBucketDecision, ...]
    mutex_collisions: tuple[MutexCollisionRecord, ...] = field(default_factory=tuple)
    overlap_markers: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    cache_hit: bool = False
    status_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "config_hash": self.config_hash,
            "revision": self.revision,
            "cache_hit": self.cache_hit,
            "status_code": self.status_code,
            "decisions": [d.to_dict() for d in self.decisions],
            "mutex_collisions": [c.to_dict() for c in self.mutex_collisions],
            "overlap_markers": list(self.overlap_markers),
        }
