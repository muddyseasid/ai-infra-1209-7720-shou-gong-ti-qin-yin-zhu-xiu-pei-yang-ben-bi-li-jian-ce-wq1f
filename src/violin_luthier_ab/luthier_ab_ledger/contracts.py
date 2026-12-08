"""Contracts for A/B dispatch ledger persistence and atomic bundle export."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class LedgerBatchReceipt:
    """Receipt returned after recording an A/B dispatch batch into SQLite WAL."""

    receipt_id: str
    batch_id: str
    config_hash: str
    revision: int
    status_code: str
    replayed: bool
    read_only_fallback: bool
    fallback_diagnostic: str | None = None
    recorded_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "batch_id": self.batch_id,
            "config_hash": self.config_hash,
            "revision": self.revision,
            "status_code": self.status_code,
            "replayed": self.replayed,
            "read_only_fallback": self.read_only_fallback,
            "fallback_diagnostic": self.fallback_diagnostic,
            "recorded_at": self.recorded_at,
        }


@dataclass(frozen=True)
class LedgerBundleExport:
    """Result of atomically exporting A/B assignments, breaker trips, and propagation logs."""

    ok: bool
    destination: str
    exported_receipts: int
    exported_trips: int
    bytes_written: int = 0
    reason_code: str = "OK"
    error: str | None = None
    exported_verdicts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "destination": self.destination,
            "exported_receipts": self.exported_receipts,
            "exported_trips": self.exported_trips,
            "exported_verdicts": self.exported_verdicts,
            "bytes_written": self.bytes_written,
            "reason_code": self.reason_code,
            "error": self.error,
        }


@dataclass(frozen=True)
class LedgerHealthOverview:
    """Overview of recorded A/B dispatch receipts and circuit-breaker trips."""

    total_receipts: int
    total_breaker_trips: int
    total_assignments: int
    total_rejected_ood: int
    read_only_fallback: bool
    fallback_diagnostic: str | None
    active_hashes_seen: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_receipts": self.total_receipts,
            "total_breaker_trips": self.total_breaker_trips,
            "total_assignments": self.total_assignments,
            "total_rejected_ood": self.total_rejected_ood,
            "read_only_fallback": self.read_only_fallback,
            "fallback_diagnostic": self.fallback_diagnostic,
            "active_hashes_seen": list(self.active_hashes_seen),
        }
