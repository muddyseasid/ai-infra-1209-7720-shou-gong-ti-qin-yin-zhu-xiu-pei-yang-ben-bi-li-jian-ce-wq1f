"""Sudden glitch detection for pickup probes and probe/workstation isolation.

A "毛刺" (sudden glitch) is a sharp, mostly transient deviation of one probe
sample away from the probe's robust baseline (median / MAD).  When a probe
glitches, the probe *and its whole workstation* are quarantined from the
monitoring verdict; every other workstation keeps being judged normally.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from violin_luthier_ab.probe_workstation_guard.contracts import (
    GUARD_STATUS_GLITCH_ISOLATED,
    GUARD_STATUS_NO_TELEMETRY,
    GUARD_STATUS_OK,
    PROBE_STATUS_UNCHECKED,
    ProbeGlitchHit,
    ProbeGuardReport,
    ProbeSignal,
    WorkstationIsolation,
)

DEFAULT_PROBE_GUARD_CFG: dict[str, Any] = {
    "min_series_points": 3,
    "glitch_robust_z": 6.0,
    "glitch_min_abs_deviation": 0.10,
    "transience_return_ratio": 0.55,
    "severe_robust_z": 20.0,
}

_SAMPLE_KEYS = ("samples", "signal", "series", "values", "buzz_samples", "rates", "readings")
_PROBE_ID_KEYS = ("probe_id", "id", "probe", "probe_code")
_STATION_ID_KEYS = ("workstation_id", "station_id", "workstation", "station", "bench_id")


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return float(ordered[mid])
    return 0.5 * (float(ordered[mid - 1]) + float(ordered[mid]))


def _percentile(sorted_values: Sequence[float], p: float) -> float:
    """Linear-interpolated percentile on an already sorted sequence."""
    if not sorted_values:
        return 0.0
    pos = (len(sorted_values) - 1) * p
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_values[lo])
    return float(sorted_values[lo] * (hi - pos) + sorted_values[hi] * (pos - lo))


def _robust_scale(values: Sequence[float], median: float) -> float:
    """Outlier-resistant scale: 1.4826*MAD, IQR fallback, tiny relative floor."""
    abs_dev = [abs(v - median) for v in values]
    mad = _median(abs_dev)
    mad_scale = 1.4826 * mad
    ordered = sorted(values)
    iqr_scale = 0.7413 * (_percentile(ordered, 0.75) - _percentile(ordered, 0.25))
    floor = 1e-12 * max(1.0, abs(float(median)))
    return max(mad_scale, iqr_scale, floor)


def _as_finite_series(raw: Any) -> tuple[float, ...]:
    if raw is None:
        return ()
    if isinstance(raw, (str, bytes)):
        raise ValueError("probe signal must be a numeric sequence, not a string")
    try:
        seq = tuple(float(v) for v in raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"probe signal contains non-numeric values: {raw!r}") from exc
    for v in seq:
        if not math.isfinite(v):
            raise ValueError(f"probe signal contains non-finite value: {v!r}")
    return seq


def extract_probe_signals(payload: Mapping[str, Any]) -> tuple[ProbeSignal, ...]:
    """Extract probe signals from any supported monitoring payload shape.

    Supported shapes:
    - ``{"probe_telemetry": {"probes": [{probe_id, workstation_id, signal}]}}``
    - ``{"probes": [...]}``
    - ``{"workstations": [{"workstation_id", "probes": [{...signal}]}]}``
    - flat workstation blocks carrying ``probe_id``/``signal`` themselves.
    """
    signals: list[ProbeSignal] = []
    seen: set[tuple[str, str]] = set()

    def _add(raw_probe: Mapping[str, Any], station_hint: str = "") -> None:
        probe_id = str(next((raw_probe[k] for k in _PROBE_ID_KEYS if k in raw_probe), "")).strip()
        station_id = str(
            next((raw_probe[k] for k in _STATION_ID_KEYS if k in raw_probe), station_hint)
        ).strip()
        sample_raw = next((raw_probe[k] for k in _SAMPLE_KEYS if k in raw_probe), None)
        samples = _as_finite_series(sample_raw)
        if not probe_id:
            probe_id = f"probe-{len(signals) + 1:03d}"
        if not station_id:
            station_id = "WORKSTATION-DEFAULT"
        key = (probe_id, station_id)
        if key in seen:
            return
        seen.add(key)
        label = str(raw_probe.get("label") or raw_probe.get("name") or "")
        signals.append(ProbeSignal(probe_id=probe_id, workstation_id=station_id, samples=samples, label=label))

    probe_tel = payload.get("probe_telemetry")
    if isinstance(probe_tel, Mapping):
        raw_probes = probe_tel.get("probes") or probe_tel.get("signals") or ()
        if isinstance(raw_probes, Sequence) and not isinstance(raw_probes, (str, bytes)):
            for item in raw_probes:
                if isinstance(item, Mapping):
                    _add(item)

    raw_top_probes = payload.get("probes")
    if isinstance(raw_top_probes, Sequence) and not isinstance(raw_top_probes, (str, bytes)):
        for item in raw_top_probes:
            if isinstance(item, Mapping):
                _add(item)

    raw_stations = payload.get("workstations")
    if isinstance(raw_stations, Sequence) and not isinstance(raw_stations, (str, bytes)):
        for station in raw_stations:
            if not isinstance(station, Mapping):
                continue
            station_id = str(next((station[k] for k in _STATION_ID_KEYS if k in station), "")).strip()
            nested_probes = station.get("probes")
            if isinstance(nested_probes, Sequence) and not isinstance(nested_probes, (str, bytes)):
                for probe in nested_probes:
                    if isinstance(probe, Mapping):
                        _add(probe, station_hint=station_id)
            # A workstation block may itself carry one aggregated probe signal.
            if any(k in station for k in _SAMPLE_KEYS):
                probe_id = str(station.get("probe_id") or f"{station_id}-MAIN").strip()
                _add(
                    {
                        "probe_id": probe_id,
                        "workstation_id": station_id,
                        "signal": next((station[k] for k in _SAMPLE_KEYS if k in station), None),
                        "label": str(station.get("name") or station.get("label") or ""),
                    },
                    station_hint=station_id,
                )

    return tuple(signals)


def detect_probe_glitches(
    probe: ProbeSignal | Mapping[str, Any] | Sequence[float],
    cfg: Mapping[str, Any] | None = None,
) -> ProbeGlitchHit | None:
    """Detect a sudden transient glitch on one probe; return a hit or ``None``."""
    if isinstance(probe, ProbeSignal):
        probe_id = probe.probe_id
        station_id = probe.workstation_id
        values = list(probe.samples)
    elif isinstance(probe, Mapping):
        probe_id = str(next((probe[k] for k in _PROBE_ID_KEYS if k in probe), "probe"))
        station_id = str(next((probe[k] for k in _STATION_ID_KEYS if k in probe), "WORKSTATION-DEFAULT"))
        raw = next((probe[k] for k in _SAMPLE_KEYS if k in probe), None)
        values = list(_as_finite_series(raw))
    else:
        probe_id = "probe"
        station_id = "WORKSTATION-DEFAULT"
        values = list(_as_finite_series(probe))

    params = dict(DEFAULT_PROBE_GUARD_CFG)
    if cfg:
        params.update({k: v for k, v in cfg.items() if v is not None})

    n = len(values)
    min_points = int(params["min_series_points"])
    if n < min_points:
        return None

    median = _median(values)
    mad = _median([abs(v - median) for v in values])
    # MAD-first scale stays outlier-resistant; IQR/floor handle constant-ish
    # baselines (e.g. baseline 0.05 plus a single hard glitch).
    robust_scale = _robust_scale(values, median)

    z_threshold = float(params["glitch_robust_z"])
    min_abs = float(params["glitch_min_abs_deviation"])
    return_ratio = float(params["transience_return_ratio"])
    severe_z = float(params["severe_robust_z"])

    candidate_indices: list[int] = []
    peak_idx = -1
    peak_dev = -1.0
    peak_z = 0.0
    for i, value in enumerate(values):
        dev = abs(value - median)
        rz = 0.6745 * dev / robust_scale if robust_scale > 0 else 0.0
        is_extreme = dev >= min_abs and rz >= z_threshold
        if not is_extreme:
            continue

        transient = True
        if 0 < i < n - 1:
            neighbour_span = abs(values[i - 1] - values[i + 1])
            # The two neighbours should sit near each other (baseline) while the
            # candidate point jumps far away: a one-sample 毛刺, not a ramp.
            if dev > 0.0 and neighbour_span > return_ratio * dev:
                transient = False
        elif n >= 4:
            neighbour = values[i - 1] if i == n - 1 else values[i + 1]
            if abs(neighbour - median) > return_ratio * dev:
                transient = False

        if transient:
            candidate_indices.append(i)
            if dev > peak_dev:
                peak_dev = dev
                peak_idx = i
                peak_z = rz

    if not candidate_indices:
        return None

    # Merge adjacent candidate indices into one contiguous glitch event.
    event_indices = tuple(candidate_indices)
    severity = "SEVERE_GLITCH" if peak_z >= severe_z or peak_dev >= 5.0 * min_abs else "GLITCH"
    return ProbeGlitchHit(
        probe_id=probe_id,
        workstation_id=station_id,
        indices=event_indices,
        peak_index=peak_idx if peak_idx >= 0 else event_indices[0],
        peak_value=float(values[peak_idx]) if peak_idx >= 0 else float(values[event_indices[0]]),
        baseline_median=float(median),
        mad_scale=float(robust_scale),
        max_deviation=float(peak_dev),
        max_robust_z=float(peak_z),
        severity=severity,
    )


def evaluate_probe_fleet(
    probes: Sequence[ProbeSignal | Mapping[str, Any] | Sequence[float]] | Mapping[str, Any],
    cfg: Mapping[str, Any] | None = None,
) -> ProbeGuardReport:
    """Evaluate every probe, isolate glitched probes and their workstations."""
    if isinstance(probes, Mapping):
        signals = extract_probe_signals(probes)
    else:
        signals = []
        for item in probes:
            if isinstance(item, ProbeSignal):
                signals.append(item)
            elif isinstance(item, Mapping):
                signals.extend(extract_probe_signals({"probes": [item]}))
            else:
                signals.append(ProbeSignal(probe_id=f"probe-{len(signals) + 1:03d}",
                                           workstation_id="WORKSTATION-DEFAULT",
                                           samples=tuple(_as_finite_series(item))))

    if not signals:
        return ProbeGuardReport(
            probes_total=0,
            probes_checked=0,
            status_code=GUARD_STATUS_NO_TELEMETRY,
        )

    hits: list[ProbeGlitchHit] = []
    unchecked: list[str] = []
    glitched_probe_ids: list[str] = []
    isolated_station_ids: set[str] = set()
    station_probe_ids: dict[str, list[str]] = {}
    station_glitch_indices: dict[str, list[int]] = {}

    for sig in signals:
        station_probe_ids.setdefault(sig.workstation_id, []).append(sig.probe_id)
        if len(sig.samples) < int((cfg or DEFAULT_PROBE_GUARD_CFG).get("min_series_points", 3)):
            unchecked.append(sig.probe_id)
            continue
        hit = detect_probe_glitches(sig, cfg=cfg)
        if hit is not None:
            hits.append(hit)
            glitched_probe_ids.append(sig.probe_id)
            isolated_station_ids.add(sig.workstation_id)
            station_glitch_indices.setdefault(sig.workstation_id, []).extend(hit.indices)

    isolations: list[WorkstationIsolation] = []
    active_stations: list[str] = []
    for station_id in sorted(station_probe_ids):
        all_ids = tuple(station_probe_ids[station_id])
        if station_id in isolated_station_ids:
            bad_ids = tuple(
                h.probe_id for h in hits if h.workstation_id == station_id
            )
            isolations.append(
                WorkstationIsolation(
                    workstation_id=station_id,
                    status_code="WORKSTATION_ISOLATED",
                    reason_code="PROBE_GLITCH_ISOLATION",
                    glitched_probe_ids=bad_ids,
                    all_probe_ids=all_ids,
                    glitch_indices=tuple(sorted(set(station_glitch_indices.get(station_id, [])))),
                )
            )
        else:
            active_stations.append(station_id)
            isolations.append(
                WorkstationIsolation(
                    workstation_id=station_id,
                    status_code="WORKSTATION_ACTIVE",
                    reason_code="ALL_PROBES_HEALTHY",
                    all_probe_ids=all_ids,
                )
            )

    status = GUARD_STATUS_GLITCH_ISOLATED if hits else GUARD_STATUS_OK
    return ProbeGuardReport(
        probes_total=len(signals),
        probes_checked=len(signals) - len(unchecked),
        hits=tuple(hits),
        workstation_isolations=tuple(isolations),
        glitched_probe_ids=tuple(glitched_probe_ids),
        isolated_probe_ids=tuple(glitched_probe_ids),
        isolated_workstation_ids=tuple(sorted(isolated_station_ids)),
        active_workstation_ids=tuple(sorted(active_stations)),
        unchecked_probe_ids=tuple(unchecked),
        status_code=status,
    )


def partition_station_blocks(
    station_blocks: Sequence[Mapping[str, Any]],
    guard: ProbeGuardReport,
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    """Split normalized workstation blocks into (active, isolated) by guard report."""
    isolated = set(guard.isolated_workstation_ids)
    active: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    for block in station_blocks:
        station_id = str(block.get("workstation_id") or block.get("station_id") or "")
        if station_id in isolated:
            quarantined.append(dict(block))
        else:
            active.append(dict(block))
    return tuple(active), tuple(quarantined)


__all__ = [
    "DEFAULT_PROBE_GUARD_CFG",
    "ProbeGlitchHit",
    "ProbeGuardReport",
    "ProbeSignal",
    "WorkstationIsolation",
    "detect_probe_glitches",
    "evaluate_probe_fleet",
    "extract_probe_signals",
    "partition_station_blocks",
]
