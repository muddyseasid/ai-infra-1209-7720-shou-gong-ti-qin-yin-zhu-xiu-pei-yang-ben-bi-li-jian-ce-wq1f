"""Contracts for pickup-probe glitch detection and workstation isolation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PROBE_STATUS_HEALTHY = "PROBE_HEALTHY"
PROBE_STATUS_GLITCH = "PROBE_GLITCH_ISOLATED"
PROBE_STATUS_UNCHECKED = "PROBE_UNCHECKED_SHORT_SERIES"

WORKSTATION_STATUS_ACTIVE = "WORKSTATION_ACTIVE"
WORKSTATION_STATUS_ISOLATED = "WORKSTATION_ISOLATED"
WORKSTATION_STATUS_EMPTY = "WORKSTATION_NO_PROBES"

GUARD_STATUS_OK = "OK"
GUARD_STATUS_GLITCH_ISOLATED = "PROBE_GLITCH_ISOLATION"
GUARD_STATUS_NO_TELEMETRY = "NO_PROBE_TELEMETRY"


@dataclass(frozen=True)
class ProbeGlitchHit:
    """A single sudden-glitch detection on one pickup probe signal."""

    probe_id: str
    workstation_id: str
    indices: tuple[int, ...]
    peak_index: int
    peak_value: float
    baseline_median: float
    mad_scale: float
    max_deviation: float
    max_robust_z: float
    severity: str
    reason_code: str = "PROBE_GLITCH_DETECTED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "probe_id": self.probe_id,
            "workstation_id": self.workstation_id,
            "indices": list(self.indices),
            "peak_index": self.peak_index,
            "peak_value": round(self.peak_value, 9),
            "baseline_median": round(self.baseline_median, 9),
            "mad_scale": round(self.mad_scale, 9),
            "max_deviation": round(self.max_deviation, 9),
            "max_robust_z": round(self.max_robust_z, 6),
            "severity": self.severity,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class WorkstationIsolation:
    """Isolation decision for one workstation after a probe glitch."""

    workstation_id: str
    status_code: str
    reason_code: str
    glitched_probe_ids: tuple[str, ...] = ()
    all_probe_ids: tuple[str, ...] = ()
    glitch_indices: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "workstation_id": self.workstation_id,
            "status_code": self.status_code,
            "reason_code": self.reason_code,
            "glitched_probe_ids": list(self.glitched_probe_ids),
            "all_probe_ids": list(self.all_probe_ids),
            "glitch_indices": list(self.glitch_indices),
        }


@dataclass(frozen=True)
class ProbeGuardReport:
    """Fleet-wide probe guard result with isolated probes and workstations."""

    probes_total: int
    probes_checked: int
    hits: tuple[ProbeGlitchHit, ...] = ()
    workstation_isolations: tuple[WorkstationIsolation, ...] = ()
    glitched_probe_ids: tuple[str, ...] = ()
    isolated_probe_ids: tuple[str, ...] = ()
    isolated_workstation_ids: tuple[str, ...] = ()
    active_workstation_ids: tuple[str, ...] = ()
    unchecked_probe_ids: tuple[str, ...] = ()
    status_code: str = GUARD_STATUS_OK

    def to_dict(self) -> dict[str, Any]:
        return {
            "status_code": self.status_code,
            "probes_total": self.probes_total,
            "probes_checked": self.probes_checked,
            "hits": [h.to_dict() for h in self.hits],
            "workstation_isolations": [w.to_dict() for w in self.workstation_isolations],
            "glitched_probe_ids": list(self.glitched_probe_ids),
            "isolated_probe_ids": list(self.isolated_probe_ids),
            "isolated_workstation_ids": list(self.isolated_workstation_ids),
            "active_workstation_ids": list(self.active_workstation_ids),
            "unchecked_probe_ids": list(self.unchecked_probe_ids),
        }


@dataclass(frozen=True)
class ProbeSignal:
    """Normalized pickup-probe signal attached to a workstation."""

    probe_id: str
    workstation_id: str
    samples: tuple[float, ...]
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "probe_id": self.probe_id,
            "workstation_id": self.workstation_id,
            "label": self.label,
            "samples": list(self.samples),
        }
