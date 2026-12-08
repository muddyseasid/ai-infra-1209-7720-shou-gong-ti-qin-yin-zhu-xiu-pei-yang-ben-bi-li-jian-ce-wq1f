"""Hash-verified ledger recording, summary inspection, and atomic bundle export."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Sequence

from violin_luthier_ab.luthier_ab_ledger.contracts import (
    LedgerBatchReceipt,
    LedgerBundleExport,
    LedgerHealthOverview,
)
from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.soundpost_ortho_matrix.contracts import OrthoMatrixOutcome
from violin_luthier_ab.violin_exp_registry.service import assert_registry_hash_current


def _compute_receipt_id(outcome: OrthoMatrixOutcome, rejected_ood: Sequence[dict[str, Any]]) -> str:
    canonical = {
        "batch_id": outcome.batch_id,
        "config_hash": outcome.config_hash,
        "revision": outcome.revision,
        "decisions": [(d.ticket_id, d.layer_id, d.assigned_arm) for d in outcome.decisions],
        "rejected": [str(r.get("ticket_id", "")) for r in rejected_ood],
    }
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return f"ab-{outcome.batch_id}-{digest}"


def record_dispatch_outcome(
    store: LuthierRegistryStore,
    outcome: OrthoMatrixOutcome,
    rejected_tickets: Sequence[dict[str, Any]] = (),
    registry_id: str = "workshop-soundpost-ab",
    receipt_id: str | None = None,
) -> LedgerBatchReceipt:
    """Verify active config_hash matches registry edition and persist assignment receipt."""
    assert_registry_hash_current(store, outcome.config_hash, registry_id=registry_id)

    effective_id = receipt_id or _compute_receipt_id(outcome, rejected_tickets)
    assignments_payload = [d.to_dict() for d in outcome.decisions]
    rejected_payload = [dict(r) for r in rejected_tickets]

    row = store.append_assignment_receipt(
        receipt_id=effective_id,
        batch_id=outcome.batch_id,
        config_hash=outcome.config_hash,
        revision=outcome.revision,
        status_code=outcome.status_code,
        assignments=assignments_payload,
        rejected=rejected_payload,
    )
    return LedgerBatchReceipt(
        receipt_id=row["receipt_id"],
        batch_id=outcome.batch_id,
        config_hash=row["config_hash"],
        revision=int(row["revision"]),
        status_code=row["status_code"],
        replayed=bool(row["replayed"]),
        read_only_fallback=store.read_only_fallback,
        fallback_diagnostic=store.fallback_diagnostic,
        recorded_at=row["recorded_at"],
    )


def build_ledger_overview(store: LuthierRegistryStore, limit: int = 100) -> LedgerHealthOverview:
    """Aggregate dispatch receipts and circuit-breaker history."""
    receipts = store.query_ledger_receipts(limit=limit)
    trips = store.query_trip_history()

    hashes: list[str] = []
    seen: set[str] = set()
    total_assignments = 0
    total_rejected = 0
    for rec in receipts:
        h = str(rec["config_hash"])
        if h not in seen:
            seen.add(h)
            hashes.append(h)
        total_assignments += len(rec["assignments"])
        total_rejected += len(rec["rejected"])

    return LedgerHealthOverview(
        total_receipts=len(receipts),
        total_breaker_trips=len(trips),
        total_assignments=total_assignments,
        total_rejected_ood=total_rejected,
        read_only_fallback=store.read_only_fallback,
        fallback_diagnostic=store.fallback_diagnostic,
        active_hashes_seen=tuple(hashes),
    )


def export_ab_ledger_bundle(
    store: LuthierRegistryStore,
    destination: str | Path,
    limit: int = 100,
) -> LedgerBundleExport:
    """Atomically write ledger overview, receipts, breaker trips, and propagation logs to JSON."""
    receipts = store.query_ledger_receipts(limit=limit)
    trips = store.query_trip_history()
    propagation = store.query_propagation_events()
    verdicts = store.query_verdict_records(limit=limit)
    overview = build_ledger_overview(store, limit=limit)
    payload = {
        "overview": overview.to_dict(),
        "breaker_trips": trips,
        "propagation_log": propagation,
        "monitoring_verdicts": verdicts,
        "receipts": receipts,
    }
    res = store.atomic_dump_json(destination, payload)
    if not res.get("ok"):
        return LedgerBundleExport(
            ok=False,
            destination=str(destination),
            exported_receipts=0,
            exported_trips=0,
            bytes_written=0,
            reason_code=str(res.get("reason_code", "EXPORT_PATH_NOT_WRITABLE")),
            error=res.get("error"),
        )
    return LedgerBundleExport(
        ok=True,
        destination=str(res["path"]),
        exported_receipts=len(receipts),
        exported_trips=len(trips),
        exported_verdicts=len(verdicts),
        bytes_written=int(res["bytes"]),
        reason_code="OK",
        error=None,
    )
