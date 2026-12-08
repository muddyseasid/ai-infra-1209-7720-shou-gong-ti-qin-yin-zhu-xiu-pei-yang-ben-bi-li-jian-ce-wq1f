"""Contracts for consolidated stop-repair / release verdict records and book."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

SCHEMA_VERSION = "1.0"

DISPOSITION_STOP_REPAIR = "STOP_REPAIR"
DISPOSITION_RELEASE = "RELEASE"
DISPOSITION_PENDING_REVIEW = "PENDING_REVIEW"
DISPOSITIONS: tuple[str, ...] = (
    DISPOSITION_STOP_REPAIR,
    DISPOSITION_RELEASE,
    DISPOSITION_PENDING_REVIEW,
)

CONCLUSION_LABELS_ZH: dict[str, str] = {
    DISPOSITION_STOP_REPAIR: "停修",
    DISPOSITION_RELEASE: "放行",
    DISPOSITION_PENDING_REVIEW: "待复核",
}

SCOPE_LAYER = "layer"
SCOPE_WORKSTATION = "workstation"
SCOPE_FLEET = "fleet"

# Review/hold reason codes.
HOLD_ZERO_ZERO_VARIANCE = "ZERO_ZERO_VARIANCE_HOLD"
HOLD_EMPTY_ARM = "EMPTY_ARM_GUARD_HOLD"
HOLD_INSUFFICIENT_SAMPLES = "INSUFFICIENT_SAMPLES_HOLD"
HOLD_EMPTY_BUCKET = "EMPTY_BUCKET_GUARD"
HOLD_ALL_STATIONS_ISOLATED = "ALL_WORKSTATIONS_ISOLATED"
HOLD_NO_ACTIVE_TELEMETRY = "NO_ACTIVE_WORKSTATION_TELEMETRY"
HOLD_PROBE_GLITCH_ISOLATION = "PROBE_GLITCH_ISOLATION"
HOLD_NO_TELEMETRY = "NO_TELEMETRY"

VERDICT_BOOK_FILE = "monitoring_verdict_book.json"


@dataclass(frozen=True)
class VerdictRecord:
    """One consolidated monitoring conclusion (停修 / 放行 / 待复核).

    The record is fully JSON-serializable so it can be persisted to the
    verdict book and read back for audit.  A PENDING_REVIEW record never
    carries ``release_evidence=True``; ``preserved_disposition`` keeps the
    previous conclusion for manual re-review.
    """

    verdict_id: str
    recorded_at: str
    recorded_epoch: int
    scope: str
    batch_id: str
    run_id: str
    layer_id: str
    disposition: str
    conclusion_label: str
    review_required: bool
    release_evidence: bool
    basis: tuple[dict[str, Any], ...]
    metrics: dict[str, Any] = field(default_factory=dict)
    station_id: str | None = None
    preserved_disposition: str | None = None
    preserved_label: str | None = None
    hold_reason_code: str | None = None
    breaker_status_code: str | None = None
    breaker_tripped: bool = False
    winning_rule: str | None = None
    raw_breaker_status_code: str | None = None
    uplift_status_code: str | None = None
    zero_zero_variance: bool = False
    probe_status: str | None = None
    isolated_probe_ids: tuple[str, ...] = ()
    isolated_workstation_ids: tuple[str, ...] = ()
    active_workstation_ids: tuple[str, ...] = ()
    noise_scale_code: str | None = None
    noise_rule_id: str | None = None
    noise_basis_hash: str | None = None
    station_verdicts: tuple[dict[str, Any], ...] = ()
    config_hash: str | None = None
    revision: int | None = None
    registry_commit: dict[str, Any] | None = None
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "verdict_id": self.verdict_id,
            "recorded_at": self.recorded_at,
            "recorded_epoch": self.recorded_epoch,
            "scope": self.scope,
            "batch_id": self.batch_id,
            "run_id": self.run_id,
            "layer_id": self.layer_id,
            "station_id": self.station_id,
            "disposition": self.disposition,
            "conclusion_label": self.conclusion_label,
            "review_required": self.review_required,
            "release_evidence": self.release_evidence,
            "preserved_disposition": self.preserved_disposition,
            "preserved_label": self.preserved_label,
            "hold_reason_code": self.hold_reason_code,
            "breaker_status_code": self.breaker_status_code,
            "breaker_tripped": self.breaker_tripped,
            "winning_rule": self.winning_rule,
            "raw_breaker_status_code": self.raw_breaker_status_code,
            "uplift_status_code": self.uplift_status_code,
            "zero_zero_variance": self.zero_zero_variance,
            "probe_status": self.probe_status,
            "isolated_probe_ids": list(self.isolated_probe_ids),
            "isolated_workstation_ids": list(self.isolated_workstation_ids),
            "active_workstation_ids": list(self.active_workstation_ids),
            "noise_scale_code": self.noise_scale_code,
            "noise_rule_id": self.noise_rule_id,
            "noise_basis_hash": self.noise_basis_hash,
            "metrics": dict(self.metrics),
            "basis": [dict(b) for b in self.basis],
            "station_verdicts": [dict(v) for v in self.station_verdicts],
            "config_hash": self.config_hash,
            "revision": self.revision,
            "registry_commit": None if self.registry_commit is None else dict(self.registry_commit),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "VerdictRecord":
        return cls(
            verdict_id=str(data["verdict_id"]),
            recorded_at=str(data.get("recorded_at", "")),
            recorded_epoch=int(data.get("recorded_epoch", 0)),
            scope=str(data.get("scope", SCOPE_LAYER)),
            batch_id=str(data.get("batch_id", "")),
            run_id=str(data.get("run_id", "")),
            layer_id=str(data.get("layer_id", "")),
            disposition=str(data["disposition"]),
            conclusion_label=str(data.get("conclusion_label") or CONCLUSION_LABELS_ZH.get(str(data["disposition"]), "")),
            review_required=bool(data.get("review_required", False)),
            release_evidence=bool(data.get("release_evidence", False)),
            basis=tuple(dict(b) for b in data.get("basis", ())),
            metrics=dict(data.get("metrics", {})),
            station_id=data.get("station_id"),
            preserved_disposition=data.get("preserved_disposition"),
            preserved_label=data.get("preserved_label"),
            hold_reason_code=data.get("hold_reason_code"),
            breaker_status_code=data.get("breaker_status_code"),
            breaker_tripped=bool(data.get("breaker_tripped", False)),
            winning_rule=data.get("winning_rule"),
            raw_breaker_status_code=data.get("raw_breaker_status_code"),
            uplift_status_code=data.get("uplift_status_code"),
            zero_zero_variance=bool(data.get("zero_zero_variance", False)),
            probe_status=data.get("probe_status"),
            isolated_probe_ids=tuple(data.get("isolated_probe_ids", ())),
            isolated_workstation_ids=tuple(data.get("isolated_workstation_ids", ())),
            active_workstation_ids=tuple(data.get("active_workstation_ids", ())),
            noise_scale_code=data.get("noise_scale_code"),
            noise_rule_id=data.get("noise_rule_id"),
            noise_basis_hash=data.get("noise_basis_hash"),
            station_verdicts=tuple(dict(v) for v in data.get("station_verdicts", ())),
            config_hash=data.get("config_hash"),
            revision=data.get("revision"),
            registry_commit=data.get("registry_commit"),
            schema_version=str(data.get("schema_version", SCHEMA_VERSION)),
        )
