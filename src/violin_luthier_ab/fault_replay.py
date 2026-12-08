"""Deterministic fault replay and seeded fuzzing for the monitoring verdict entry.

Provides built-in adversarial scenarios (probe glitch isolation, burst pop with
heavy suppression, seasonal gradual buzz tide, all-zero zero-variance hold) and
a seeded fuzzer that exercises the full pure adjudication chain while checking
the safety invariants from the task specification.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Mapping, Sequence

from violin_luthier_ab.monitoring_verdict import evaluate_monitoring_fleet

FUZZ_SEED_DEFAULT = 20261208

_STABLE_CTRL = [0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.03,
                0.05, 0.04, 0.04, 0.05, 0.03, 0.04, 0.05, 0.04]


# ---------------------------------------------------------------------------
# Built-in scenarios
# ---------------------------------------------------------------------------

def scenario_probe_glitch_fleet() -> dict[str, Any]:
    return {
        "scenario_id": "probe_glitch_isolation",
        "title": "探头突发毛刺：隔离故障探头与工位，其他工位照常判定",
        "payload": {
            "run_id": "fault-probe-glitch-fleet",
            "batch_id": "fault-probe-glitch-batch",
            "dispatch_epoch": 1765200000,
            "layer_id": "luthier_matching_algo",
            "probe_telemetry": {
                "probes": [
                    {"probe_id": "P-ALPHA-1", "workstation_id": "WS-ALPHA",
                     "signal": [0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.06,
                                0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.05]},
                    {"probe_id": "P-BETA-1", "workstation_id": "WS-BETA",
                     "signal": [0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 1.25,
                                0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.05]},
                    {"probe_id": "P-GAMMA-1", "workstation_id": "WS-GAMMA",
                     "signal": [0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.05,
                                0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.05]},
                ]
            },
            "workstations": [
                {
                    "workstation_id": "WS-ALPHA", "name": "一号工位",
                    "observed_counts": {"control_master": 120, "treat_acoustic_nn": 120},
                    "control_arm": "control_master", "treatment_arm": "treat_acoustic_nn",
                    "control_buzz_rates": _STABLE_CTRL,
                    "treatment_buzz_rates": [0.03, 0.04, 0.03, 0.04, 0.02, 0.03, 0.04, 0.03,
                                             0.03, 0.04, 0.02, 0.03, 0.04, 0.03, 0.03, 0.03],
                },
                {
                    "workstation_id": "WS-BETA", "name": "二号工位（探头毛刺）",
                    "observed_counts": {"control_master": 80, "treat_acoustic_nn": 80},
                    "control_arm": "control_master", "treatment_arm": "treat_acoustic_nn",
                    "control_buzz_rates": [0.04] * 16,
                    # This station's counts look alarming, but its probe glitches:
                    # the whole workstation must be excluded from adjudication.
                    "treatment_buzz_rates": [0.05, 0.06, 0.05, 0.06, 0.05, 0.06, 0.95, 0.06,
                                              0.05, 0.06, 0.05, 0.06, 0.05, 0.06, 0.05, 0.06],
                },
                {
                    "workstation_id": "WS-GAMMA", "name": "三号工位（换季干燥）",
                    "observed_counts": {"control_master": 96, "treat_acoustic_nn": 96},
                    "control_arm": "control_master", "treatment_arm": "treat_acoustic_nn",
                    "control_buzz_rates": _STABLE_CTRL,
                    "treatment_buzz_rates": [round(0.03 + i * 0.009, 4) for i in range(16)],
                },
            ],
        },
        "expect": {
            "fleet_disposition": "STOP_REPAIR",
            "isolated_workstation_ids": ["WS-BETA"],
            "active_workstation_ids": ["WS-ALPHA", "WS-GAMMA"],
            "station": {
                "WS-ALPHA": "RELEASE",
                "WS-BETA": "PENDING_REVIEW",
                "WS-GAMMA": "STOP_REPAIR",
            },
            "noise_scale_station": {"WS-GAMMA": "LIGHT"},
        },
    }


def scenario_burst_heavy_suppress() -> dict[str, Any]:
    return {
        "scenario_id": "burst_pop_heavy_suppress",
        "title": "突发爆音：系统裁定重手抑噪，避免误停且留复查依据",
        "payload": {
            "run_id": "fault-burst-heavy",
            "batch_id": "fault-burst-batch",
            "dispatch_epoch": 1765200000,
            "layer_id": "luthier_matching_algo",
            "probe_telemetry": {"probes": [
                {"probe_id": "P-MAIN", "workstation_id": "WS-MAIN",
                 "signal": [0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.06,
                            0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.05]}
            ]},
            "workstations": [
                {
                    "workstation_id": "WS-MAIN", "name": "爆音工位",
                    "observed_counts": {"control_master": 110, "treat_acoustic_nn": 110},
                    "control_arm": "control_master", "treatment_arm": "treat_acoustic_nn",
                    "control_buzz_rates": _STABLE_CTRL,
                    "treatment_buzz_rates": [0.04, 0.05, 0.03, 0.06, 0.04, 0.05, 0.92, 0.04,
                                             0.05, 0.04, 0.05, 0.88, 0.04, 0.03, 0.05, 0.04],
                }
            ],
        },
        "expect": {
            "fleet_disposition": "RELEASE",
            "noise_scale": "HEAVY",
            "raw_breaker_tripped": True,
            "cleaned_breaker_tripped": False,
            "basis_hash_present": True,
        },
    }


def scenario_seasonal_gradual() -> dict[str, Any]:
    return {
        "scenario_id": "seasonal_gradual_tide",
        "title": "换季干燥渐进杂音潮：轻量趋势保持抑噪，杂音潮不被抹平",
        "payload": {
            "run_id": "fault-seasonal-gradual",
            "batch_id": "fault-seasonal-batch",
            "dispatch_epoch": 1765200000,
            "layer_id": "luthier_matching_algo",
            "workstations": [
                {
                    "workstation_id": "WS-DRY", "name": "换季干燥工位",
                    "observed_counts": {"control_master": 100, "treat_acoustic_nn": 100},
                    "control_arm": "control_master", "treatment_arm": "treat_acoustic_nn",
                    "control_buzz_rates": [0.04, 0.04, 0.05, 0.04, 0.04, 0.05, 0.04, 0.04,
                                           0.05, 0.04, 0.04, 0.04, 0.05, 0.04, 0.04, 0.04],
                    "treatment_buzz_rates": [round(0.03 + i * 0.01, 4) for i in range(16)],
                }
            ],
        },
        "expect": {
            "fleet_disposition": "STOP_REPAIR",
            "noise_scale": "LIGHT",
            "cleaned_breaker_tripped": True,
            "gradual_pattern": True,
        },
    }


def scenario_zero_zero_pending(preserve_prior: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "run_id": "fault-zero-zero",
        "batch_id": "fault-zero-zero-batch",
        "dispatch_epoch": 1765200000,
        "layer_id": "luthier_matching_algo",
        "workstations": [
            {
                "workstation_id": "WS-ZERO", "name": "全零计数工位",
                "observed_counts": {"control_master": 80, "treat_acoustic_nn": 80},
                "control_arm": "control_master", "treatment_arm": "treat_acoustic_nn",
                "control_buzz_rates": [0.0] * 16,
                "treatment_buzz_rates": [0.0] * 16,
            }
        ],
    }
    if preserve_prior:
        payload["prior_conclusion"] = "STOP_REPAIR"
    return {
        "scenario_id": "zero_zero_pending_with_prior" if preserve_prior else "zero_zero_pending_no_prior",
        "title": "对照与实验组全零零方差：保留原结论待复核，不作放行证据",
        "payload": payload,
        "expect": {
            "fleet_disposition": "PENDING_REVIEW",
            "release_evidence": False,
            "zero_zero_variance": True,
            "preserved_disposition": "STOP_REPAIR" if preserve_prior else None,
        },
    }


BUILTIN_SCENARIOS: dict[str, dict[str, Any]] = {
    s["scenario_id"]: s
    for s in (
        scenario_probe_glitch_fleet(),
        scenario_burst_heavy_suppress(),
        scenario_seasonal_gradual(),
        scenario_zero_zero_pending(True),
        scenario_zero_zero_pending(False),
    )
}


# ---------------------------------------------------------------------------
# Replay + expectation checks
# ---------------------------------------------------------------------------

def _station_by_id(bundle: Mapping[str, Any]) -> dict[str, Any]:
    return {str(st["workstation_id"]): st for st in bundle.get("stations", ())}


def check_expectations(bundle: Mapping[str, Any], expect: Mapping[str, Any]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    verdict = bundle["verdict"]
    stations = _station_by_id(bundle)
    guard = bundle.get("probe_guard", {})

    def add(name: str, passed: bool, detail: Any = "") -> None:
        checks.append({"name": name, "pass": bool(passed), "detail": detail})

    if "fleet_disposition" in expect:
        add("fleet_disposition", verdict.get("disposition") == expect["fleet_disposition"],
            f"expected={expect['fleet_disposition']} actual={verdict.get('disposition')}")
    if "release_evidence" in expect:
        add("release_evidence", bool(verdict.get("release_evidence")) is bool(expect["release_evidence"]),
            f"release_evidence={verdict.get('release_evidence')}")
    if "zero_zero_variance" in expect:
        add("zero_zero_variance", bool(verdict.get("zero_zero_variance")) is bool(expect["zero_zero_variance"]),
            f"zero_zero_variance={verdict.get('zero_zero_variance')}")
    if "preserved_disposition" in expect:
        add("preserved_disposition",
            verdict.get("preserved_disposition") == expect["preserved_disposition"],
            f"preserved={verdict.get('preserved_disposition')}")
    if "isolated_workstation_ids" in expect:
        add("isolated_workstation_ids",
            sorted(guard.get("isolated_workstation_ids", [])) == sorted(expect["isolated_workstation_ids"]),
            f"isolated={guard.get('isolated_workstation_ids')}")
    if "active_workstation_ids" in expect:
        add("active_workstation_ids",
            sorted(guard.get("active_workstation_ids", [])) == sorted(expect["active_workstation_ids"]),
            f"active={guard.get('active_workstation_ids')}")
    for sid, disp in expect.get("station", {}).items():
        st = stations.get(sid)
        actual = (st or {}).get("verdict", {}).get("disposition")
        add(f"station_disposition:{sid}", actual == disp, f"expected={disp} actual={actual}")
    for sid, scale in expect.get("noise_scale_station", {}).items():
        st = stations.get(sid) or {}
        actual = ((st.get("noise") or {}).get("applied_scale"))
        add(f"noise_scale:{sid}", actual == scale, f"expected={scale} actual={actual}")
    if "noise_scale" in expect:
        add("noise_scale", verdict.get("noise_scale_code") == expect["noise_scale"],
            f"expected={expect['noise_scale']} actual={verdict.get('noise_scale_code')}")
        # The governing noise decision must carry a review basis hash.
        add("noise_basis_hash", bool(verdict.get("noise_basis_hash")),
            f"basis_hash={verdict.get('noise_basis_hash')}")
    if expect.get("basis_hash_present"):
        hashes = [n.get("treatment_decision", {}).get("basis_hash") for n in bundle.get("noise_policies", [])]
        add("basis_hash_present", any(hashes), f"hashes={hashes}")
    if "raw_breaker_tripped" in expect:
        raw_tripped = any((st.get("raw_breaker") or {}).get("tripped") for st in bundle.get("stations", []))
        add("raw_breaker_tripped", raw_tripped is bool(expect["raw_breaker_tripped"]), f"raw_tripped={raw_tripped}")
    if "cleaned_breaker_tripped" in expect:
        cleaned_tripped = any((st.get("cleaned_breaker") or {}).get("tripped") for st in bundle.get("stations", []))
        add("cleaned_breaker_tripped", cleaned_tripped is bool(expect["cleaned_breaker_tripped"]),
            f"cleaned_tripped={cleaned_tripped}")
    if "gradual_pattern" in expect:
        gradual = any(
            ((n.get("treatment_decision") or {}).get("pattern") or {}).get("gradual_tide_detected")
            for n in bundle.get("noise_policies", [])
        )
        add("gradual_pattern", gradual is True, f"gradual={gradual}")
    return checks


def replay_payload(payload: Mapping[str, Any], monitoring_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Run one payload through the fleet evaluator and return a replay report."""
    evaluation = evaluate_monitoring_fleet(payload, monitoring_cfg=monitoring_cfg)
    bundle = evaluation.bundle
    expect = payload.get("_expect") if isinstance(payload, Mapping) else None
    checks = check_expectations(bundle, expect) if isinstance(expect, Mapping) else []
    return {
        "ok": all(c["pass"] for c in checks) if checks else True,
        "checks": checks,
        "verdict": bundle["verdict"],
        "probe_guard_status": bundle["probe_guard"]["status_code"],
        "noise_scales": {n["workstation_id"]: n["applied_scale"] for n in bundle["noise_policies"]},
        "station_dispositions": {
            st["workstation_id"]: {"status": st["status"], "disposition": st["verdict"]["disposition"]}
            for st in bundle["stations"]
        },
        "bundle": bundle,
    }


def replay_scenario(scenario: str | Mapping[str, Any], monitoring_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Replay a built-in scenario id or an explicit scenario/payload mapping."""
    if isinstance(scenario, str):
        if scenario not in BUILTIN_SCENARIOS:
            raise KeyError(f"unknown built-in scenario: {scenario!r}; known: {sorted(BUILTIN_SCENARIOS)}")
        scenario = BUILTIN_SCENARIOS[scenario]
    scenario = dict(scenario)
    scenario_id = str(scenario.get("scenario_id") or "custom")
    title = str(scenario.get("title") or "")
    payload = scenario.get("payload")
    if not isinstance(payload, Mapping):
        # The mapping itself may be a raw monitoring payload.
        payload = scenario
    payload = dict(payload)
    if isinstance(scenario.get("expect"), Mapping):
        payload["_expect"] = scenario["expect"]
    report = replay_payload(payload, monitoring_cfg=monitoring_cfg)
    report["scenario_id"] = scenario_id
    report["title"] = title
    return report


def replay_all_builtins(monitoring_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    results = [replay_scenario(sid, monitoring_cfg) for sid in sorted(BUILTIN_SCENARIOS)]
    return {
        "mode": "fault-replay",
        "total": len(results),
        "passed": sum(1 for r in results if r["ok"]),
        "failed": sum(1 for r in results if not r["ok"]),
        "all_passed": all(r["ok"] for r in results),
        "scenarios": [
            {
                "scenario_id": r["scenario_id"],
                "title": r["title"],
                "ok": r["ok"],
                "verdict": r["verdict"]["disposition"],
                "checks": r["checks"],
            }
            for r in results
        ],
    }


def replay_input_file(path: str | Path, monitoring_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Load a replay JSON file: a payload, a scenario, or ``{"scenarios": [...]}``."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, Mapping) and isinstance(data.get("scenarios"), list):
        reports = [replay_scenario(item, monitoring_cfg) for item in data["scenarios"]]
        return {
            "mode": "fault-replay-file",
            "input": str(path),
            "total": len(reports),
            "passed": sum(1 for r in reports if r["ok"]),
            "failed": sum(1 for r in reports if not r["ok"]),
            "all_passed": all(r["ok"] for r in reports),
            "reports": reports,
        }
    if isinstance(data, Mapping) and ("scenario_id" in data or "expect" in data):
        report = replay_scenario(data, monitoring_cfg)
        report["input"] = str(path)
        return report
    report = replay_payload(data, monitoring_cfg=monitoring_cfg)
    report["input"] = str(path)
    return report


# ---------------------------------------------------------------------------
# Seeded fuzzing
# ---------------------------------------------------------------------------

def _jittered_series(rng: random.Random, kind: str, n: int = 16) -> list[float]:
    if kind == "zero":
        return [0.0] * n
    if kind == "gradual":
        base = 0.03 + rng.random() * 0.01
        step = 0.008 + rng.random() * 0.004
        return [round(base + i * step + rng.uniform(-0.002, 0.002), 5) for i in range(n)]
    if kind == "burst":
        series = [round(0.03 + rng.random() * 0.03, 4) for _ in range(n)]
        for _ in range(rng.randint(1, 2)):
            series[rng.randrange(2, n - 2)] = round(0.7 + rng.random() * 0.4, 3)
        return series
    return [round(0.03 + rng.random() * 0.03, 4) for _ in range(n)]  # healthy low


def generate_fuzz_payload(rng: random.Random, case_index: int) -> dict[str, Any]:
    station_kinds = ["healthy", "healthy", "burst", "gradual", "zero", "probe_glitch"]
    n_stations = rng.randint(1, 4)
    stations: list[dict[str, Any]] = []
    probes: list[dict[str, Any]] = []
    kind_counts: dict[str, int] = {}
    for si in range(n_stations):
        kind = rng.choice(station_kinds)
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
        sid = f"WS-F{case_index:03d}-{si:02d}"
        ctrl = [round(0.035 + rng.random() * 0.02, 4) for _ in range(16)]
        treat = _jittered_series(rng, "zero" if kind == "zero" else ("gradual" if kind == "gradual" else "burst" if kind == "burst" else "healthy"))
        count = rng.randint(60, 140)
        stations.append({
            "workstation_id": sid,
            "name": f"Fuzz工位{si}",
            "observed_counts": {"control_master": count, "treat_acoustic_nn": count},
            "control_arm": "control_master",
            "treatment_arm": "treat_acoustic_nn",
            "control_buzz_rates": ctrl if kind != "zero" else [0.0] * 16,
            "treatment_buzz_rates": treat,
        })
        if kind == "probe_glitch":
            signal = [round(0.04 + rng.random() * 0.02, 4) for _ in range(16)]
            signal[rng.randrange(5, 11)] = round(0.9 + rng.random() * 0.4, 3)
            probes.append({"probe_id": f"P-F{case_index:03d}-{si}", "workstation_id": sid, "signal": signal})
        elif rng.random() < 0.5:
            probes.append({"probe_id": f"P-F{case_index:03d}-{si}", "workstation_id": sid,
                           "signal": [round(0.04 + rng.random() * 0.02, 4) for _ in range(16)]})
    payload: dict[str, Any] = {
        "run_id": f"fuzz-{case_index:04d}",
        "batch_id": f"fuzz-batch-{case_index:04d}",
        "dispatch_epoch": 1765200000 + case_index,
        "layer_id": "luthier_matching_algo",
        "workstations": stations,
    }
    if probes:
        payload["probe_telemetry"] = {"probes": probes}
    return payload


def run_fuzz(seed: int = FUZZ_SEED_DEFAULT, cases: int = 120,
              monitoring_cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    rng = random.Random(seed)
    case_results: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    kind_totals: dict[str, int] = {}

    for idx in range(cases):
        payload = generate_fuzz_payload(rng, idx)
        for st in payload["workstations"]:
            pass
        # Count station kinds from payload structure for the summary.
        case_kinds: list[str] = []
        probe_stations = {p["workstation_id"] for p in payload.get("probe_telemetry", {}).get("probes", [])
                          if max(p["signal"]) > 0.5}
        for st in payload["workstations"]:
            treat = st["treatment_buzz_rates"]
            if all(v == 0.0 for v in treat):
                kind = "zero"
            elif st["workstation_id"] in probe_stations:
                kind = "probe_glitch"
            elif max(treat) > 0.5:
                kind = "burst"
            elif max(treat) - min(treat) > 0.05 and treat[-1] > treat[0]:
                kind = "gradual"
            else:
                kind = "healthy"
            case_kinds.append(kind)
            kind_totals[kind] = kind_totals.get(kind, 0) + 1

        try:
            evaluation = evaluate_monitoring_fleet(payload, monitoring_cfg=monitoring_cfg)
            bundle = evaluation.bundle
            # The whole bundle must be JSON-serializable for readback.
            json.dumps(bundle, ensure_ascii=False)
            verdict = bundle["verdict"]
            station_map = {st["workstation_id"]: st for st in bundle["stations"]}

            if verdict["disposition"] not in ("STOP_REPAIR", "RELEASE", "PENDING_REVIEW"):
                violations.append({"case": idx, "rule": "invalid_disposition", "value": verdict["disposition"]})

            for st in payload["workstations"]:
                sid = st["workstation_id"]
                child = station_map[sid]["verdict"]
                if all(v == 0.0 for v in st["treatment_buzz_rates"]) and all(v == 0.0 for v in st["control_buzz_rates"]):
                    if child["disposition"] != "PENDING_REVIEW" or child["release_evidence"]:
                        violations.append({"case": idx, "rule": "zero_zero_must_hold", "station": sid,
                                           "disposition": child["disposition"], "release_evidence": child["release_evidence"]})
                if sid in probe_stations:
                    if station_map[sid]["status"] != "ISOLATED":
                        violations.append({"case": idx, "rule": "glitch_station_not_isolated", "station": sid,
                                            "status": station_map[sid]["status"]})
                    if sid not in bundle["probe_guard"]["isolated_workstation_ids"]:
                        violations.append({"case": idx, "rule": "glitch_station_missing_from_guard", "station": sid})

            # Other stations must always receive a normal verdict evaluation.
            for st in payload["workstations"]:
                sid = st["workstation_id"]
                if sid not in probe_stations and sid not in station_map:
                    violations.append({"case": idx, "rule": "station_not_judged", "station": sid})

            if not verdict.get("basis"):
                violations.append({"case": idx, "rule": "missing_basis"})

            case_results.append({
                "case": idx,
                "kinds": case_kinds,
                "fleet_disposition": verdict["disposition"],
                "isolated": bundle["probe_guard"]["isolated_workstation_ids"],
                "noise_scales": {n["workstation_id"]: n["applied_scale"] for n in bundle["noise_policies"]},
            })
        except Exception as exc:  # noqa: BLE001 - fuzz must surface and count crashes
            violations.append({"case": idx, "rule": "exception", "error": f"{type(exc).__name__}: {exc}"})
            case_results.append({"case": idx, "error": f"{type(exc).__name__}: {exc}"})

    # Determinism check: regenerate case 0 from a fresh seeded generator.
    fresh = random.Random(seed)
    payload0 = generate_fuzz_payload(fresh, 0)
    eval0 = evaluate_monitoring_fleet(payload0, monitoring_cfg=monitoring_cfg)
    first = next((r for r in case_results if r["case"] == 0), None)
    deterministic = bool(first and first.get("fleet_disposition") == eval0.bundle["verdict"]["disposition"])

    return {
        "mode": "fuzz",
        "seed": seed,
        "cases": cases,
        "ok": not violations,
        "violation_count": len(violations),
        "violations": violations[:50],
        "station_kind_totals": kind_totals,
        "deterministic_replay": deterministic,
        "disposition_totals": _count_dispositions(case_results),
        "case_results": case_results,
    }


def _count_dispositions(results: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    totals = {"STOP_REPAIR": 0, "RELEASE": 0, "PENDING_REVIEW": 0, "ERROR": 0}
    for r in results:
        disp = r.get("fleet_disposition")
        if disp in totals:
            totals[disp] += 1
        else:
            totals["ERROR"] += 1
    return totals


__all__ = [
    "BUILTIN_SCENARIOS",
    "FUZZ_SEED_DEFAULT",
    "check_expectations",
    "generate_fuzz_payload",
    "replay_all_builtins",
    "replay_input_file",
    "replay_payload",
    "replay_scenario",
    "run_fuzz",
    "scenario_burst_heavy_suppress",
    "scenario_probe_glitch_fleet",
    "scenario_seasonal_gradual",
    "scenario_zero_zero_pending",
]
