"""Experiment registry versioning, effective window overlap marking, and circuit-break commits."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

from violin_luthier_ab.luthier_store import LuthierRegistryStore, RegistryHashMismatchError
from violin_luthier_ab.violin_exp_registry.contracts import (
    PROPAGATION_TARGETS,
    ArmWeightSpec,
    BreakerPolicySpec,
    ExperimentEdition,
    ExperimentLayerSpec,
    RegistryCommitReceipt,
    WindowOverlapConflict,
)


def _parse_layers(raw_layers: Sequence[dict[str, Any]]) -> tuple[ExperimentLayerSpec, ...]:
    parsed: list[ExperimentLayerSpec] = []
    for item in raw_layers:
        start = int(item["effective_start"])
        end = int(item["effective_end"])
        if end <= start:
            raise ValueError(f"layer {item.get('layer_id')} has effective_end <= effective_start")
        raw_arms = item.get("arms") or []
        if not raw_arms:
            raise ValueError(f"layer {item.get('layer_id')} must declare at least one arm")
        arms = tuple(
            ArmWeightSpec(arm_id=str(a["arm_id"]), weight=float(a["weight"]))
            for a in raw_arms
        )
        if any(a.weight < 0.0 for a in arms) or sum(a.weight for a in arms) <= 0.0:
            raise ValueError(f"layer {item.get('layer_id')} has invalid arm weights")
        parsed.append(
            ExperimentLayerSpec(
                layer_id=str(item["layer_id"]),
                layer_salt=str(item["layer_salt"]),
                mutex_domain=str(item["mutex_domain"]),
                priority=int(item["priority"]),
                effective_start=start,
                effective_end=end,
                active=bool(item.get("active", True)),
                tripped=bool(item.get("tripped", False)),
                fallback_arm=str(item["fallback_arm"]),
                arms=arms,
            )
        )
    parsed.sort(key=lambda lyr: (lyr.mutex_domain, -lyr.priority, lyr.layer_id))
    return tuple(parsed)


def detect_overlapping_windows(layers: Sequence[ExperimentLayerSpec]) -> tuple[WindowOverlapConflict, ...]:
    """Detect and mark overlapping half-open effective windows within the same mutex_domain."""
    conflicts: list[WindowOverlapConflict] = []
    active_layers = [lyr for lyr in layers if lyr.active]
    for i in range(len(active_layers)):
        for j in range(i + 1, len(active_layers)):
            a, b = active_layers[i], active_layers[j]
            if a.mutex_domain != b.mutex_domain:
                continue
            ov_start = max(a.effective_start, b.effective_start)
            ov_end = min(a.effective_end, b.effective_end)
            if ov_start < ov_end:
                conflicts.append(
                    WindowOverlapConflict(
                        mutex_domain=a.mutex_domain,
                        layer_a=a.layer_id,
                        layer_b=b.layer_id,
                        overlap_start=ov_start,
                        overlap_end=ov_end,
                    )
                )
    return tuple(conflicts)


def compute_registry_hash(spec: dict[str, Any]) -> str:
    """Compute canonical 16-hex SHA-256 hash over layers and breaker thresholds."""
    layers = _parse_layers(spec.get("layers") or ())
    bp_raw = spec.get("breaker_policy") or {}
    canonical = {
        "registry_id": str(spec.get("registry_id", "workshop-soundpost-ab")),
        "breaker_policy": {
            "max_buzz_rework_rate": round(float(bp_raw.get("max_buzz_rework_rate", 0.14)), 8),
            "max_rework_zscore": round(float(bp_raw.get("max_rework_zscore", 2.75)), 8),
            "srm_chi2_critical": round(float(bp_raw.get("srm_chi2_critical", 6.635)), 8),
            "min_arm_samples": int(bp_raw.get("min_arm_samples", 15)),
        },
        "layers": [lyr.to_dict() for lyr in layers],
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _edition_from_row(row: dict[str, Any]) -> ExperimentEdition:
    spec = row["spec"]
    bp_raw = spec.get("breaker_policy") or {}
    breaker = BreakerPolicySpec(
        max_buzz_rework_rate=float(bp_raw.get("max_buzz_rework_rate", 0.14)),
        max_rework_zscore=float(bp_raw.get("max_rework_zscore", 2.75)),
        srm_chi2_critical=float(bp_raw.get("srm_chi2_critical", 6.635)),
        min_arm_samples=int(bp_raw.get("min_arm_samples", 15)),
    )
    layers = _parse_layers(spec.get("layers") or ())
    conflicts = tuple(
        WindowOverlapConflict(
            mutex_domain=c["mutex_domain"],
            layer_a=c["layer_a"],
            layer_b=c["layer_b"],
            overlap_start=int(c["overlap_start"]),
            overlap_end=int(c["overlap_end"]),
            marker_code=str(c.get("marker_code", "OVERLAPPING_EFFECTIVE_WINDOW")),
        )
        for c in row.get("overlap_conflicts") or ()
    )
    return ExperimentEdition(
        registry_id=row["registry_id"],
        revision=int(row["revision"]),
        config_hash=row["config_hash"],
        breaker_policy=breaker,
        layers=layers,
        overlap_conflicts=conflicts,
        committed_at=str(row.get("committed_at", "")),
    )


def ensure_initial_edition(store: LuthierRegistryStore, seed_spec: dict[str, Any]) -> ExperimentEdition:
    """Seed registry edition if absent, otherwise return current edition."""
    reg_id = str(seed_spec.get("registry_id", "workshop-soundpost-ab"))
    existing = store.fetch_edition(reg_id)
    if existing is not None:
        return _edition_from_row(existing)
    return publish_experiment_edition(store, seed_spec, expected_revision=0).edition


def get_current_edition(
    store: LuthierRegistryStore,
    registry_id: str = "workshop-soundpost-ab",
) -> ExperimentEdition:
    row = store.fetch_edition(registry_id)
    if row is None:
        raise KeyError(f"experiment registry '{registry_id}' is not initialized")
    return _edition_from_row(row)


def publish_experiment_edition(
    store: LuthierRegistryStore,
    raw_spec: dict[str, Any],
    expected_revision: int | None = None,
    event_kind: str = "EDITION_PUBLISHED",
) -> RegistryCommitReceipt:
    """Publish experiment configuration with optimistic revision check and overlap tagging."""
    reg_id = str(raw_spec.get("registry_id", "workshop-soundpost-ab"))
    exp_rev = (
        int(raw_spec.get("expected_revision", raw_spec.get("revision", 0)))
        if expected_revision is None
        else expected_revision
    )
    layers = _parse_layers(raw_spec.get("layers") or ())
    conflicts = detect_overlapping_windows(layers)
    config_hash = compute_registry_hash(raw_spec)

    res = store.commit_edition(
        registry_id=reg_id,
        expected_revision=exp_rev,
        config_hash=config_hash,
        spec=dict(raw_spec),
        overlap_conflicts=[c.to_dict() for c in conflicts],
        propagation_targets=list(PROPAGATION_TARGETS),
        event_kind=event_kind,
    )
    edition = get_current_edition(store, reg_id)
    return RegistryCommitReceipt(
        edition=edition,
        evicted_cache_rows=int(res["evicted_cache_rows"]),
        propagation_targets=PROPAGATION_TARGETS,
    )


def trip_layer_circuit_breaker(
    store: LuthierRegistryStore,
    registry_id: str,
    layer_id: str,
    trigger_rule: str,
    rework_rate: float,
    rework_zscore: float,
    srm_chi2: float,
) -> RegistryCommitReceipt:
    """Flip a layer into tripped fallback mode, bump revision, and rotate config_hash."""
    current = get_current_edition(store, registry_id)
    updated_layers: list[dict[str, Any]] = []
    found = False
    for layer in current.layers:
        item = layer.to_dict()
        if layer.layer_id == layer_id:
            found = True
            item["tripped"] = True
        updated_layers.append(item)
    if not found:
        raise KeyError(f"layer '{layer_id}' not found in registry '{registry_id}'")

    new_spec = {
        "registry_id": registry_id,
        "breaker_policy": current.breaker_policy.to_dict(),
        "layers": updated_layers,
    }
    receipt = publish_experiment_edition(
        store=store,
        raw_spec=new_spec,
        expected_revision=current.revision,
        event_kind=f"BREAKER_TRIPPED:{trigger_rule}",
    )
    store.log_breaker_trip(
        registry_id=registry_id,
        layer_id=layer_id,
        trigger_rule=trigger_rule,
        rework_rate=rework_rate,
        rework_zscore=rework_zscore,
        srm_chi2=srm_chi2,
        previous_hash=current.config_hash,
        new_hash=receipt.edition.config_hash,
    )
    return receipt


def assert_registry_hash_current(
    store: LuthierRegistryStore,
    provided_hash: str,
    registry_id: str = "workshop-soundpost-ab",
) -> ExperimentEdition:
    """Verify downstream consumer config_hash matches active registry edition."""
    edition = get_current_edition(store, registry_id)
    if edition.config_hash != provided_hash:
        raise RegistryHashMismatchError(active_hash=edition.config_hash, given_hash=provided_hash)
    return edition
