"""Consolidate buzz-rework monitoring conclusions into readable verdict records.

The service is the single adjudication point for the enhanced monitoring
entry.  It wires together:

* probe/workstation glitch isolation (other stations keep being judged);
* system-adjudicated adaptive noise suppression with review basis;
* the existing Welford/SRM telemetry and priority breaker;
* Welch uplift with the all-zero zero-variance hold rule.

Hard rule implemented here: when control *and* treatment series are all-zero
with zero variance, the cycle produces no release evidence.  The consolidated
conclusion becomes ``PENDING_REVIEW`` and the previous conclusion is preserved
(``preserved_disposition``); it is never recorded as ``RELEASE``.

Records are persisted as a JSON verdict book (atomically rewritten) and can
be read back with :func:`read_verdict_book` / :class:`VerdictBook`.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from violin_luthier_ab.adaptive_noise_policy import (
    DEFAULT_NOISE_POLICY_CFG,
    NoiseSuppressionDecision,
    adjudicate_noise_suppression,
    apply_noise_suppression,
)
from violin_luthier_ab.buzz_rework_breaker import evaluate_and_apply_breaker
from violin_luthier_ab.monitoring_verdict.contracts import (
    CONCLUSION_LABELS_ZH,
    DISPOSITION_PENDING_REVIEW,
    DISPOSITION_RELEASE,
    DISPOSITION_STOP_REPAIR,
    HOLD_ALL_STATIONS_ISOLATED,
    HOLD_EMPTY_ARM,
    HOLD_EMPTY_BUCKET,
    HOLD_INSUFFICIENT_SAMPLES,
    HOLD_NO_ACTIVE_TELEMETRY,
    HOLD_NO_TELEMETRY,
    HOLD_PROBE_GLITCH_ISOLATION,
    HOLD_ZERO_ZERO_VARIANCE,
    SCHEMA_VERSION,
    SCOPE_FLEET,
    SCOPE_LAYER,
    SCOPE_WORKSTATION,
    VerdictRecord,
)
from violin_luthier_ab.probe_workstation_guard import (
    DEFAULT_PROBE_GUARD_CFG,
    ProbeGuardReport,
    evaluate_probe_fleet,
    extract_probe_signals,
)
from violin_luthier_ab.strings_uplift_eval import ArmOutcomeSeries, compute_welch_uplift
from violin_luthier_ab.tone_srm_monitor import analyze_tone_telemetry
from violin_luthier_ab.violin_exp_registry.contracts import BreakerPolicySpec, ExperimentEdition

DEFAULT_MONITORING_CFG: dict[str, Any] = {
    "welford_eps": 1e-8,
    "probe_guard": dict(DEFAULT_PROBE_GUARD_CFG),
    "noise_policy": dict(DEFAULT_NOISE_POLICY_CFG),
    "bench": {},
}


# ---------------------------------------------------------------------------
# JSON persistence helpers
# ---------------------------------------------------------------------------

def _epoch_iso(epoch: int | None = None) -> str:
    if epoch is None:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def atomic_write_json(destination: str | Path, content: Mapping[str, Any]) -> dict[str, Any]:
    """Atomically write a JSON document (tmp file + fsync + replace)."""
    dest = Path(destination)
    raw_text = json.dumps(dict(content), ensure_ascii=False, indent=2, sort_keys=False)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".verdict_", suffix=".tmp", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(raw_text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, dest)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
        return {"ok": True, "path": str(dest), "bytes": len(raw_text.encode("utf-8"))}
    except OSError as err:
        return {
            "ok": False,
            "path": str(dest),
            "reason_code": "VERDICT_BOOK_NOT_WRITABLE",
            "error": f"{type(err).__name__}: {err}",
        }


def empty_verdict_book(book_id: str = "monitoring-verdict-book") -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "book_id": book_id,
        "created_at": _epoch_iso(),
        "updated_at": _epoch_iso(),
        "summary": {"total": 0, "stop_repair": 0, "release": 0, "pending_review": 0},
        "records": [],
    }


def summarize_verdicts(records: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    summary = {"total": len(records), "stop_repair": 0, "release": 0, "pending_review": 0}
    for rec in records:
        disp = str(rec.get("disposition", ""))
        if disp == DISPOSITION_STOP_REPAIR:
            summary["stop_repair"] += 1
        elif disp == DISPOSITION_RELEASE:
            summary["release"] += 1
        elif disp == DISPOSITION_PENDING_REVIEW:
            summary["pending_review"] += 1
    return summary


def load_verdict_book(path: str | Path) -> dict[str, Any]:
    """Read a verdict book back; returns an empty book when the file is absent."""
    book_path = Path(path)
    if not book_path.exists():
        return empty_verdict_book()
    data = json.loads(book_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        raise ValueError(f"verdict book at {book_path} is not a valid JSON book")
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("summary", summarize_verdicts(data["records"]))
    return data


class VerdictBook:
    """Append-only cumulative verdict book with atomic read/write and readback."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def read(self) -> dict[str, Any]:
        return load_verdict_book(self.path)

    def append(self, record: VerdictRecord | Mapping[str, Any]) -> dict[str, Any]:
        rec_dict = record.to_dict() if isinstance(record, VerdictRecord) else dict(record)
        book = self.read()
        book["records"].append(rec_dict)
        book["updated_at"] = _epoch_iso()
        book["summary"] = summarize_verdicts(book["records"])
        write_res = atomic_write_json(self.path, book)
        if not write_res.get("ok"):
            raise OSError(write_res.get("error", "failed to write verdict book"))
        return {"ok": True, "path": str(self.path), "records": len(book["records"]),
                "verdict_id": rec_dict.get("verdict_id")}

    def records(self, limit: int | None = None) -> list[dict[str, Any]]:
        records = self.read()["records"]
        if limit is not None:
            records = records[-int(limit):]
        return list(records)

    def latest_for_layer(self, layer_id: str) -> dict[str, Any] | None:
        latest = None
        for rec in self.read()["records"]:
            if str(rec.get("layer_id")) == str(layer_id) and rec.get("scope") in (SCOPE_LAYER, SCOPE_FLEET):
                latest = rec
        return latest


# ---------------------------------------------------------------------------
# Payload normalization
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StationBlock:
    station_id: str
    label: str
    telemetry: dict[str, Any]
    is_aggregate: bool = False


def _coerce_telemetry(source: Mapping[str, Any], layer_id: str) -> dict[str, Any]:
    if isinstance(source.get("telemetry"), Mapping):
        tel = dict(source["telemetry"])
    elif isinstance(source.get("arm_telemetry"), Mapping):
        tel = dict(source["arm_telemetry"])
    else:
        tel = dict(source)
    tel.setdefault("layer_id", layer_id)
    return tel


def normalize_monitoring_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize the various supported monitoring payload shapes into stations."""
    if not isinstance(payload, Mapping):
        raise ValueError("monitoring payload must be a JSON object")

    run_id = str(
        payload.get("run_id")
        or payload.get("monitoring_run_id")
        or payload.get("dispatch_batch_id")
        or payload.get("batch_id")
        or "monitoring-run"
    )
    batch_id = str(payload.get("batch_id") or payload.get("dispatch_batch_id") or run_id)
    layer_id = str(payload.get("layer_id") or "luthier_matching_algo")
    try:
        epoch = int(payload.get("dispatch_epoch") or payload.get("epoch") or 0)
    except (TypeError, ValueError):
        epoch = 0
    prior_conclusion = payload.get("prior_conclusion") or payload.get("previous_disposition")

    stations: list[StationBlock] = []
    raw_stations = payload.get("workstations") or payload.get("station_telemetry") or payload.get("workstation_telemetry")
    if isinstance(raw_stations, Sequence) and not isinstance(raw_stations, (str, bytes)):
        for idx, item in enumerate(raw_stations):
            if not isinstance(item, Mapping):
                continue
            sid = str(
                item.get("workstation_id") or item.get("station_id") or item.get("id")
                or f"WORKSTATION-{idx + 1:02d}"
            )
            label = str(item.get("name") or item.get("label") or sid)
            stations.append(StationBlock(sid, label, _coerce_telemetry(item, layer_id), False))

    if not stations and isinstance(payload.get("arm_telemetry"), Mapping):
        agg = payload["arm_telemetry"]
        sid = str(payload.get("station_id") or agg.get("station_id") or "AGGREGATE")
        stations.append(
            StationBlock(
                sid,
                str(payload.get("station_label") or "现有监测入口聚合工位"),
                _coerce_telemetry(agg, layer_id),
                True,
            )
        )

    if not stations:
        # Probe-only payload: synthesize empty telemetry stations per workstation.
        for sig in extract_probe_signals(payload):
            if not any(s.station_id == sig.workstation_id for s in stations):
                stations.append(
                    StationBlock(
                        sig.workstation_id,
                        sig.workstation_id,
                        {"layer_id": layer_id, "control_buzz_rates": (), "treatment_buzz_rates": ()},
                        False,
                    )
                )

    return {
        "run_id": run_id,
        "batch_id": batch_id,
        "layer_id": layer_id,
        "epoch": epoch,
        "prior_conclusion": prior_conclusion,
        "stations": tuple(stations),
    }


# ---------------------------------------------------------------------------
# Adjudication
# ---------------------------------------------------------------------------

def _field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def resolve_preserved_disposition(
    prior_verdict: VerdictRecord | Mapping[str, Any] | str | None,
    current_layer_tripped: bool = False,
) -> str | None:
    """Resolve the conclusion that a hold must preserve."""
    if isinstance(prior_verdict, str):
        candidate = prior_verdict
    else:
        candidate = _field(prior_verdict, "disposition", None) if prior_verdict is not None else None
    if candidate in (DISPOSITION_STOP_REPAIR, DISPOSITION_RELEASE, DISPOSITION_PENDING_REVIEW):
        return str(candidate)
    if current_layer_tripped:
        return DISPOSITION_STOP_REPAIR
    return None


def _new_verdict_id(run_id: str, scope: str, station_id: str | None, epoch: int) -> str:
    canonical = f"{run_id}|{scope}|{station_id or ''}|{epoch}"
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return f"VRD-{digest}"


def make_verdict_record(
    *,
    verdict_id: str,
    scope: str,
    batch_id: str,
    run_id: str,
    layer_id: str,
    disposition: str,
    recorded_at: str,
    recorded_epoch: int,
    basis: Sequence[Mapping[str, Any]],
    metrics: Mapping[str, Any] | None = None,
    station_id: str | None = None,
    review_required: bool = False,
    release_evidence: bool = False,
    preserved_disposition: str | None = None,
    hold_reason_code: str | None = None,
    breaker_status_code: str | None = None,
    breaker_tripped: bool = False,
    winning_rule: str | None = None,
    raw_breaker_status_code: str | None = None,
    uplift_status_code: str | None = None,
    zero_zero_variance: bool = False,
    probe_status: str | None = None,
    isolated_probe_ids: Sequence[str] = (),
    isolated_workstation_ids: Sequence[str] = (),
    active_workstation_ids: Sequence[str] = (),
    noise_decision: NoiseSuppressionDecision | Mapping[str, Any] | None = None,
    station_verdicts: Sequence[Mapping[str, Any]] = (),
    config_hash: str | None = None,
    revision: int | None = None,
    registry_commit: Mapping[str, Any] | None = None,
) -> VerdictRecord:
    noise_scale = _field(noise_decision, "scale_code", None) if noise_decision is not None else None
    noise_rule = _field(noise_decision, "decision_rule_id", None) if noise_decision is not None else None
    noise_hash = _field(noise_decision, "basis_hash", None) if noise_decision is not None else None
    return VerdictRecord(
        verdict_id=verdict_id,
        recorded_at=recorded_at,
        recorded_epoch=recorded_epoch,
        scope=scope,
        batch_id=batch_id,
        run_id=run_id,
        layer_id=layer_id,
        station_id=station_id,
        disposition=disposition,
        conclusion_label=CONCLUSION_LABELS_ZH.get(disposition, disposition),
        review_required=bool(review_required),
        release_evidence=bool(release_evidence),
        basis=tuple(dict(b) for b in basis),
        metrics=dict(metrics or {}),
        preserved_disposition=preserved_disposition,
        preserved_label=CONCLUSION_LABELS_ZH.get(preserved_disposition) if preserved_disposition else None,
        hold_reason_code=hold_reason_code,
        breaker_status_code=breaker_status_code,
        breaker_tripped=bool(breaker_tripped),
        winning_rule=winning_rule,
        raw_breaker_status_code=raw_breaker_status_code,
        uplift_status_code=uplift_status_code,
        zero_zero_variance=bool(zero_zero_variance),
        probe_status=probe_status,
        isolated_probe_ids=tuple(isolated_probe_ids),
        isolated_workstation_ids=tuple(isolated_workstation_ids),
        active_workstation_ids=tuple(active_workstation_ids),
        noise_scale_code=noise_scale,
        noise_rule_id=noise_rule,
        noise_basis_hash=noise_hash,
        station_verdicts=tuple(dict(v) for v in station_verdicts),
        config_hash=config_hash,
        revision=revision,
        registry_commit=None if registry_commit is None else dict(registry_commit),
    )


def adjudicate_scope_verdict(
    *,
    scope: str,
    batch_id: str,
    run_id: str,
    layer_id: str,
    station_id: str | None = None,
    breaker: Any = None,
    uplift: Any = None,
    zero_zero_variance: bool = False,
    isolated: bool = False,
    probe_status: str | None = None,
    isolated_probe_ids: Sequence[str] = (),
    isolated_workstation_ids: Sequence[str] = (),
    active_workstation_ids: Sequence[str] = (),
    noise_decision: NoiseSuppressionDecision | Mapping[str, Any] | None = None,
    prior_verdict: VerdictRecord | Mapping[str, Any] | str | None = None,
    current_layer_tripped: bool = False,
    metrics: Mapping[str, Any] | None = None,
    basis_extra: Sequence[Mapping[str, Any]] = (),
    recorded_at: str | None = None,
    recorded_epoch: int | None = None,
    verdict_id: str | None = None,
    config_hash: str | None = None,
    revision: int | None = None,
) -> VerdictRecord:
    """Apply the deterministic stop/release/hold rule set for one scope."""
    epoch = int(recorded_epoch if recorded_epoch is not None else time.time())
    ts = recorded_at or _epoch_iso(epoch)
    vid = verdict_id or _new_verdict_id(run_id, scope, station_id, epoch)
    preserved = resolve_preserved_disposition(prior_verdict, current_layer_tripped)

    breaker_tripped = bool(_field(breaker, "tripped", False))
    breaker_status = _field(breaker, "status_code", None)
    winning_rule = _field(breaker, "winning_rule", None)
    raw_breaker_status = _field(breaker, "raw_status_code", None)
    uplift_status = _field(uplift, "status_code", None)

    basis: list[dict[str, Any]] = [dict(b) for b in basis_extra]
    basis.append(
        {
            "code": "VERDICT_INPUTS",
            "breaker_status_code": breaker_status,
            "breaker_tripped": breaker_tripped,
            "winning_rule": winning_rule,
            "uplift_status_code": uplift_status,
            "zero_zero_variance": zero_zero_variance,
            "isolated": isolated,
        }
    )

    disposition = DISPOSITION_PENDING_REVIEW
    hold: str | None = None
    review_required = True
    release_evidence = False

    if isolated:
        hold = HOLD_PROBE_GLITCH_ISOLATION
        basis.append(
            {"code": HOLD_PROBE_GLITCH_ISOLATION, "detail": "拾音探头突发毛刺，探头与所在工位已隔离，该工位数据不参与停修/放行判定"}
        )
    elif breaker_tripped:
        disposition = DISPOSITION_STOP_REPAIR
        review_required = False
        hold = None
        basis.append(
            {
                "code": "BREAKER_TRIPPED",
                "rule_id": winning_rule,
                "detail": f"安全优先级仲裁命中 {winning_rule}，结论：停修并回切兜底",
            }
        )
    elif breaker_status == "EMPTY_BUCKET_GUARD":
        hold = HOLD_EMPTY_BUCKET
        basis.append({"code": HOLD_EMPTY_BUCKET, "detail": "空桶防护触发，无有效计数，不得据此放行"})
    elif breaker_status == "INSUFFICIENT_SAMPLES_HOLD":
        hold = HOLD_INSUFFICIENT_SAMPLES
        basis.append({"code": HOLD_INSUFFICIENT_SAMPLES, "detail": "样本量不足下限，保留判定待补样复核"})
    elif zero_zero_variance:
        hold = HOLD_ZERO_ZERO_VARIANCE
        basis.append(
            {
                "code": HOLD_ZERO_ZERO_VARIANCE,
                "detail": "对照组与实验组全零且零方差：统计量无区分度，保留原结论待复核，不作为放行证据",
                "preserved_disposition": preserved,
            }
        )
    elif uplift_status == "EMPTY_ARM_GUARD":
        hold = HOLD_EMPTY_ARM
        basis.append({"code": HOLD_EMPTY_ARM, "detail": "实验臂为空，缺少对照证据，保留原结论待复核"})
    elif breaker_status == "BREAKER_CLEAR":
        disposition = DISPOSITION_RELEASE
        review_required = False
        release_evidence = True
        hold = None
        basis.append(
            {
                "code": "BREAKER_CLEAR",
                "detail": "样本充足且全部安全规则未命中，杂音返修计数支持放行结论",
            }
        )
    else:
        hold = HOLD_NO_TELEMETRY if breaker is None and uplift is None else "UNRESOLVED_MONITORING_STATE"
        basis.append({"code": hold, "detail": "缺少可裁决的监测结果，保留原结论待复核"})

    return make_verdict_record(
        verdict_id=vid,
        scope=scope,
        batch_id=batch_id,
        run_id=run_id,
        layer_id=layer_id,
        disposition=disposition,
        recorded_at=ts,
        recorded_epoch=epoch,
        basis=basis,
        metrics=metrics or {},
        station_id=station_id,
        review_required=review_required,
        release_evidence=release_evidence,
        preserved_disposition=(preserved if disposition == DISPOSITION_PENDING_REVIEW else None),
        hold_reason_code=hold,
        breaker_status_code=breaker_status,
        breaker_tripped=breaker_tripped,
        winning_rule=winning_rule if disposition == DISPOSITION_STOP_REPAIR else None,
        raw_breaker_status_code=raw_breaker_status,
        uplift_status_code=uplift_status,
        zero_zero_variance=zero_zero_variance,
        probe_status=probe_status,
        isolated_probe_ids=isolated_probe_ids,
        isolated_workstation_ids=isolated_workstation_ids,
        active_workstation_ids=active_workstation_ids,
        noise_decision=noise_decision,
        config_hash=config_hash,
        revision=revision,
    )


# ---------------------------------------------------------------------------
# Fleet evaluation
# ---------------------------------------------------------------------------

@dataclass
class MonitoringFleetEvaluation:
    """Result of the pure fleet monitoring adjudication (no store/IO)."""

    bundle: dict[str, Any]
    binding_telemetry: Any = None
    binding_layer_id: str | None = None
    binding_station_id: str | None = None
    binding_winning_rule: str | None = None
    cleaned_telemetry_by_station: dict[str, Any] = field(default_factory=dict)


def _section(cfg: Mapping[str, Any] | None, name: str, defaults: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    if cfg and isinstance(cfg.get(name), Mapping):
        merged.update(dict(cfg[name]))
    return merged


def _default_edition(layer_id: str) -> ExperimentEdition:
    return ExperimentEdition(
        registry_id="workshop-soundpost-ab",
        revision=1,
        config_hash="local-default",
        breaker_policy=BreakerPolicySpec(),
        layers=(),
    )


def _is_all_zero(series: Sequence[float]) -> bool:
    return len(series) > 0 and all(float(v) == 0.0 for v in series)


def evaluate_monitoring_fleet(
    payload: Mapping[str, Any],
    monitoring_cfg: Mapping[str, Any] | None = None,
    edition: ExperimentEdition | None = None,
    prior_verdict: VerdictRecord | Mapping[str, Any] | str | None = None,
    current_layer_tripped: bool | None = None,
) -> MonitoringFleetEvaluation:
    """Run probe isolation -> noise adjudication -> stats/breaker/uplift -> verdict.

    Pure function: performs no SQLite or file IO.  The returned bundle is fully
    JSON-serializable; ``binding_telemetry`` carries the cleaned telemetry of
    the fleet's winning stop station for optional registry trip application.
    """
    normalized = normalize_monitoring_payload(payload)
    run_id = normalized["run_id"]
    batch_id = normalized["batch_id"]
    layer_id = normalized["layer_id"]
    epoch = normalized["epoch"]
    cfg = dict(monitoring_cfg or {})
    eps = float(cfg.get("welford_eps", 1e-8))
    probe_cfg = _section(cfg, "probe_guard", DEFAULT_PROBE_GUARD_CFG)
    noise_cfg = _section(cfg, "noise_policy", DEFAULT_NOISE_POLICY_CFG)

    if edition is None:
        edition = _default_edition(layer_id)
    if current_layer_tripped is None:
        layer = next((lyr for lyr in edition.layers if lyr.layer_id == layer_id), None)
        current_layer_tripped = bool(layer.tripped) if layer is not None else False

    guard: ProbeGuardReport = evaluate_probe_fleet(payload, cfg=probe_cfg)
    isolated_stations = set(guard.isolated_workstation_ids)
    isolation_by_station = {w.workstation_id: w for w in guard.workstation_isolations}

    explicit_prior = normalized["prior_conclusion"]
    effective_prior = explicit_prior if explicit_prior else prior_verdict

    ts = _epoch_iso()
    now_epoch = int(time.time())

    station_dicts: list[dict[str, Any]] = []
    child_records: list[VerdictRecord] = []
    cleaned_tel_map: dict[str, Any] = {}
    binding: tuple[tuple[int, str], str, Any] | None = None  # ((-priority? sort key), station_id, tel)
    noise_policy_dicts: list[dict[str, Any]] = []

    for block in normalized["stations"]:
        sid = block.station_id
        tel_src = block.telemetry
        station_basis: list[dict[str, Any]] = []
        noise_info: dict[str, Any] | None = None
        child: VerdictRecord

        iso = isolation_by_station.get(sid)
        station_status = "ACTIVE"
        if sid in isolated_stations:
            station_status = "ISOLATED"
            child = adjudicate_scope_verdict(
                scope=SCOPE_WORKSTATION,
                batch_id=batch_id,
                run_id=run_id,
                layer_id=layer_id,
                station_id=sid,
                isolated=True,
                probe_status=guard.status_code,
                isolated_probe_ids=iso.glitched_probe_ids if iso else (),
                isolated_workstation_ids=(sid,),
                active_workstation_ids=guard.active_workstation_ids,
                prior_verdict=effective_prior,
                current_layer_tripped=current_layer_tripped,
                metrics={"station_label": block.label, "is_aggregate": block.is_aggregate,
                         "isolation": iso.to_dict() if iso else None},
                basis_extra=[
                    {"code": "WORKSTATION_ISOLATED", "detail": f"工位 {sid} 的探头突发毛刺，"
                     f"隔离探头 {list(iso.glitched_probe_ids) if iso else []}，该工位不参与判定"}
                ],
                recorded_at=ts,
                recorded_epoch=now_epoch,
                config_hash=edition.config_hash,
                revision=edition.revision,
            )
            station_dicts.append(
                {
                    "workstation_id": sid,
                    "label": block.label,
                    "status": station_status,
                    "is_aggregate": block.is_aggregate,
                    "isolation": iso.to_dict() if iso else None,
                    "probe_hits": [h.to_dict() for h in guard.hits if h.workstation_id == sid],
                    "verdict": child.to_dict(),
                }
            )
            child_records.append(child)
            continue

        ctrl_arm = str(tel_src.get("control_arm", "control_master"))
        treat_arm = str(tel_src.get("treatment_arm", "treat_acoustic_nn"))
        ctrl_series = tuple(float(v) for v in (tel_src.get("control_buzz_rates") or tel_src.get("control_values") or ()))
        treat_series = tuple(float(v) for v in (tel_src.get("treatment_buzz_rates") or tel_src.get("treatment_values") or ()))
        observed_counts = tel_src.get("observed_counts") or {}
        if isinstance(tel_src.get("expected_weights"), Mapping):
            expected_weights = {str(k): float(v) for k, v in tel_src["expected_weights"].items()}
        else:
            layer_spec = next((lyr for lyr in edition.layers if lyr.layer_id == str(tel_src.get("layer_id", layer_id))), None)
            if layer_spec is None and edition.layers:
                layer_spec = edition.layers[0]
            expected_weights = {a.arm_id: a.weight for a in layer_spec.arms} if layer_spec is not None else {
                ctrl_arm: 0.5, treat_arm: 0.5
            }
        chi2_critical = edition.breaker_policy.srm_chi2_critical
        raw_rate_override = tel_src.get("raw_treatment_rework_rate")

        zero_zero = _is_all_zero(ctrl_series) and _is_all_zero(treat_series)

        # --- System-adjudicated noise scale + suppression ------------------
        applied_decision: NoiseSuppressionDecision | None = None
        ctrl_decision: NoiseSuppressionDecision | None = None
        treat_decision: NoiseSuppressionDecision | None = None
        ctrl_trace = None
        treat_trace = None
        cleaned_ctrl = list(ctrl_series)
        cleaned_treat = list(treat_series)
        if treat_series:
            treat_decision = adjudicate_noise_suppression(treat_series, noise_cfg, arm_id=treat_arm)
            applied_decision = treat_decision
            treat_trace = apply_noise_suppression(treat_series, treat_decision, noise_cfg)
            cleaned_treat = list(treat_trace.cleaned)
            if ctrl_series:
                ctrl_decision = adjudicate_noise_suppression(ctrl_series, noise_cfg, arm_id=ctrl_arm)
                ctrl_trace = apply_noise_suppression(ctrl_series, treat_decision, noise_cfg)
                cleaned_ctrl = list(ctrl_trace.cleaned)
            noise_policy_dicts.append(
                {
                    "workstation_id": sid,
                    "control_arm": ctrl_arm,
                    "treatment_arm": treat_arm,
                    "applied_scale": treat_decision.scale_code,
                    "treatment_decision": treat_decision.to_dict(),
                    "control_decision": ctrl_decision.to_dict() if ctrl_decision else None,
                    "treatment_suppression": treat_trace.to_dict(),
                    "control_suppression": ctrl_trace.to_dict() if ctrl_trace else None,
                }
            )
            station_basis.append(
                {"code": "NOISE_SCALE_ADJUDICATED", "station_id": sid,
                 "scale_code": treat_decision.scale_code, "rule_id": treat_decision.decision_rule_id,
                 "basis_hash": treat_decision.basis_hash, "detail": treat_decision.rationale_zh}
            )

        # --- Telemetry / breaker / uplift on raw and cleaned series ---------
        raw_tel = analyze_tone_telemetry(
            layer_id=layer_id,
            control_arm=ctrl_arm,
            treatment_arm=treat_arm,
            observed_counts=observed_counts,
            expected_weights=expected_weights,
            control_buzz_rates=ctrl_series,
            treatment_buzz_rates=treat_series,
            chi2_critical=chi2_critical,
            eps=eps,
            raw_treatment_rework_rate=raw_rate_override,
        )
        cleaned_tel = analyze_tone_telemetry(
            layer_id=layer_id,
            control_arm=ctrl_arm,
            treatment_arm=treat_arm,
            observed_counts=observed_counts,
            expected_weights=expected_weights,
            control_buzz_rates=cleaned_ctrl,
            treatment_buzz_rates=cleaned_treat,
            chi2_critical=chi2_critical,
            eps=eps,
            raw_treatment_rework_rate=None,
        )
        raw_breaker = evaluate_and_apply_breaker(raw_tel, edition, store=None)
        # Smoothing shrinks the smoothed series' own variance (adjacent samples
        # become correlated).  Judging the z-rule on that collapsed variance
        # would manufacture significance after heavy denoising.  The cleaned
        # level drives the rate rule; the z rule keeps the raw process
        # variance scale so suppression can remove burst pops without turning
        # ordinary level differences into false stops.
        n_c = raw_tel.control_stats.sample_count or len(ctrl_series)
        n_t = raw_tel.treatment_stats.sample_count or len(treat_series)
        raw_pooled_se = math.sqrt(
            raw_tel.control_stats.variance / max(1, n_c)
            + raw_tel.treatment_stats.variance / max(1, n_t)
            + eps
        )
        adjusted_z = (
            cleaned_tel.treatment_stats.mean - cleaned_tel.control_stats.mean
        ) / raw_pooled_se if raw_pooled_se > 0 else 0.0
        judged_cleaned_tel = replace(cleaned_tel, rework_zscore=adjusted_z)
        cleaned_breaker = evaluate_and_apply_breaker(judged_cleaned_tel, edition, store=None)
        cleaned_uplift = compute_welch_uplift(
            ArmOutcomeSeries(ctrl_arm, tuple(cleaned_ctrl)),
            ArmOutcomeSeries(treat_arm, tuple(cleaned_treat)),
        )
        raw_uplift = compute_welch_uplift(
            ArmOutcomeSeries(ctrl_arm, ctrl_series),
            ArmOutcomeSeries(treat_arm, treat_series),
        ) if ctrl_series and treat_series else None

        cleaned_tel_map[sid] = judged_cleaned_tel

        if cleaned_breaker.tripped:
            winner_priority = 0
            for hit in cleaned_breaker.matched_rules:
                if hit.rule_id == cleaned_breaker.winning_rule:
                    winner_priority = hit.priority
            sort_key = (-winner_priority, cleaned_breaker.winning_rule or "")
            candidate = (sort_key, sid, cleaned_tel)
            if binding is None or candidate[0] < binding[0]:
                binding = candidate

        child = adjudicate_scope_verdict(
            scope=SCOPE_WORKSTATION if not block.is_aggregate else SCOPE_LAYER,
            batch_id=batch_id,
            run_id=run_id,
            layer_id=layer_id,
            station_id=sid,
            breaker=cleaned_breaker,
            uplift=cleaned_uplift,
            zero_zero_variance=zero_zero,
            probe_status=guard.status_code,
            isolated_workstation_ids=(),
            active_workstation_ids=guard.active_workstation_ids,
            noise_decision=applied_decision,
            prior_verdict=effective_prior,
            current_layer_tripped=current_layer_tripped,
            metrics={
                "station_label": block.label,
                "is_aggregate": block.is_aggregate,
                "control_samples": len(ctrl_series),
                "treatment_samples": len(treat_series),
                "raw_treatment_rework_rate": round(raw_tel.treatment_rework_rate, 6),
                "cleaned_treatment_rework_rate": round(judged_cleaned_tel.treatment_rework_rate, 6),
                "cleaned_rework_zscore": round(judged_cleaned_tel.rework_zscore, 6),
                "raw_breaker_status": raw_breaker.status_code,
                "cleaned_breaker_status": cleaned_breaker.status_code,
                "cleaned_uplift_status": cleaned_uplift.status_code,
                "raw_uplift_status": raw_uplift.status_code if raw_uplift else None,
                "noise_scale": applied_decision.scale_code if applied_decision else "OFF",
                "noise_basis_hash": applied_decision.basis_hash if applied_decision else None,
                "probe_hits": [h.to_dict() for h in guard.hits if h.workstation_id == sid],
            },
            basis_extra=station_basis,
            recorded_at=ts,
            recorded_epoch=now_epoch,
            config_hash=edition.config_hash,
            revision=edition.revision,
        )
        child_records.append(child)

        station_dicts.append(
            {
                "workstation_id": sid,
                "label": block.label,
                "status": station_status,
                "is_aggregate": block.is_aggregate,
                "isolation": None,
                "probe_hits": [h.to_dict() for h in guard.hits if h.workstation_id == sid],
                "noise": noise_policy_dicts[-1] if noise_policy_dicts else None,
                "raw_telemetry": raw_tel.to_dict(),
                "cleaned_telemetry": judged_cleaned_tel.to_dict(),
                "noise_z_variance_basis": "raw_process_variance",
                "raw_breaker": raw_breaker.to_dict(),
                "cleaned_breaker": cleaned_breaker.to_dict(),
                "cleaned_uplift": cleaned_uplift.to_dict(),
                "raw_uplift": raw_uplift.to_dict() if raw_uplift else None,
                "verdict": child.to_dict(),
            }
        )

    # --- Fleet-level consolidation ----------------------------------------
    active_children = [c for c, sd in zip(child_records, station_dicts) if sd["status"] == "ACTIVE"]
    isolated_children = [c for c, sd in zip(child_records, station_dicts) if sd["status"] == "ISOLATED"]

    fleet_basis: list[dict[str, Any]] = [
        {
            "code": "FLEET_CONSOLIDATION",
            "active_stations": [c.station_id for c in active_children],
            "isolated_stations": [c.station_id for c in isolated_children],
            "child_dispositions": {c.station_id: c.disposition for c in child_records},
            "rule": "停修优先；任一在判工位停修则全队停修；任一在判工位待复核则全队待复核；全部放行才放行",
        }
    ]

    governing_noise = None
    if binding is not None:
        binding_sid = binding[1]
        binding_child = next((c for c in active_children if c.station_id == binding_sid), None)
        if binding_child is not None and binding_child.noise_basis_hash:
            governing_noise = next(
                (n["treatment_decision"] for n in noise_policy_dicts if n["workstation_id"] == binding_sid),
                None,
            )
        fleet_disposition = DISPOSITION_STOP_REPAIR
        fleet_hold = None
        fleet_review = False
        fleet_release = False
        fleet_winning_rule = binding[0][1] if binding else None
        fleet_breaker_status = "BREAKER_TRIPPED"
        fleet_breaker_tripped = True
        fleet_zero_zero = False
    elif not active_children:
        fleet_disposition = DISPOSITION_PENDING_REVIEW
        fleet_hold = HOLD_ALL_STATIONS_ISOLATED if isolated_children else HOLD_NO_ACTIVE_TELEMETRY
        fleet_review = True
        fleet_release = False
        fleet_winning_rule = None
        fleet_breaker_status = None
        fleet_breaker_tripped = False
        fleet_zero_zero = any(c.zero_zero_variance for c in isolated_children)
    elif any(c.disposition == DISPOSITION_PENDING_REVIEW for c in active_children):
        pending_child = next(
            c for c in active_children if c.disposition == DISPOSITION_PENDING_REVIEW
        )
        fleet_disposition = DISPOSITION_PENDING_REVIEW
        fleet_hold = pending_child.hold_reason_code
        fleet_review = True
        fleet_release = False
        fleet_winning_rule = None
        fleet_breaker_status = pending_child.breaker_status_code
        fleet_breaker_tripped = False
        fleet_zero_zero = any(c.zero_zero_variance for c in active_children)
        governing_noise = max(
            (n["treatment_decision"] for n in noise_policy_dicts),
            key=lambda d: (d["scale_rank"], d["arm_id"]),
            default=None,
        )
    else:
        fleet_disposition = DISPOSITION_RELEASE
        fleet_hold = None
        fleet_review = False
        fleet_release = True
        fleet_winning_rule = None
        fleet_breaker_status = "BREAKER_CLEAR"
        fleet_breaker_tripped = False
        fleet_zero_zero = False
        governing_noise = max(
            (n["treatment_decision"] for n in noise_policy_dicts),
            key=lambda d: (d["scale_rank"], d["arm_id"]),
            default=None,
        )

    preserved = resolve_preserved_disposition(effective_prior, current_layer_tripped)
    fleet_record = make_verdict_record(
        verdict_id=_new_verdict_id(run_id, SCOPE_FLEET, None, now_epoch),
        scope=SCOPE_FLEET,
        batch_id=batch_id,
        run_id=run_id,
        layer_id=layer_id,
        disposition=fleet_disposition,
        recorded_at=ts,
        recorded_epoch=now_epoch,
        basis=fleet_basis,
        metrics={
            "station_count": len(normalized["stations"]),
            "active_station_count": len(active_children),
            "isolated_station_count": len(isolated_children),
            "child_dispositions": {c.station_id: c.disposition for c in child_records},
            "noise_scales": {n["workstation_id"]: n["applied_scale"] for n in noise_policy_dicts},
            "probe_guard_report": guard.to_dict(),
            "noise_policies": noise_policy_dicts,
            "preserved_disposition": preserved,
        },
        review_required=fleet_review,
        release_evidence=fleet_release,
        preserved_disposition=(preserved if fleet_disposition == DISPOSITION_PENDING_REVIEW else None),
        hold_reason_code=fleet_hold,
        breaker_status_code=fleet_breaker_status,
        breaker_tripped=fleet_breaker_tripped,
        winning_rule=fleet_winning_rule,
        uplift_status_code=None,
        zero_zero_variance=fleet_zero_zero,
        probe_status=guard.status_code,
        isolated_probe_ids=guard.isolated_probe_ids,
        isolated_workstation_ids=guard.isolated_workstation_ids,
        active_workstation_ids=guard.active_workstation_ids,
        noise_decision=governing_noise,
        station_verdicts=[c.to_dict() for c in child_records],
        config_hash=edition.config_hash,
        revision=edition.revision,
    )

    bundle = {
        "mode": "monitoring_verdict",
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "batch_id": batch_id,
        "layer_id": layer_id,
        "generated_at": ts,
        "probe_guard": guard.to_dict(),
        "noise_policies": noise_policy_dicts,
        "stations": station_dicts,
        "verdict": fleet_record.to_dict(),
    }

    binding_tel = binding[2] if binding is not None else None
    return MonitoringFleetEvaluation(
        bundle=bundle,
        binding_telemetry=binding_tel,
        binding_layer_id=layer_id if binding is not None else None,
        binding_station_id=binding[1] if binding is not None else None,
        binding_winning_rule=fleet_winning_rule,
        cleaned_telemetry_by_station=cleaned_tel_map,
    )


__all__ = [
    "DEFAULT_MONITORING_CFG",
    "MonitoringFleetEvaluation",
    "VerdictBook",
    "atomic_write_json",
    "evaluate_monitoring_fleet",
    "load_verdict_book",
    "make_verdict_record",
    "normalize_monitoring_payload",
    "resolve_preserved_disposition",
    "summarize_verdicts",
    "adjudicate_scope_verdict",
]
