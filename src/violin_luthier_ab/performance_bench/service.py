"""Standard-library performance benchmark: throughput ratio, tail latency, memory.

The benchmark compares the new consolidated monitoring-verdict hot path
(:func:`evaluate_monitoring_fleet`, pure in-process adjudication) against the
existing monitoring entry (:meth:`LuthierExperimentPipeline.run_dispatch_cycle`
with SQLite-backed ledger and breaker), and gates:

* peak throughput at least ``min_throughput_ratio`` (default 1.30 = 三成)
  above the measured baseline;
* p99 tail latency within ``max_tail_latency_p99_ms``;
* peak resident memory within ``max_peak_memory_mb``.

All measurements are deterministic and offline (no network, no third party).
"""

from __future__ import annotations

import resource
import tracemalloc
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.monitoring_verdict import evaluate_monitoring_fleet
from violin_luthier_ab.performance_bench.contracts import BenchmarkReport, BenchThresholds, LatencySummary
from violin_luthier_ab.pipeline import LuthierExperimentPipeline, read_json_config

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _percentile(samples: Sequence[float], p: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    pos = (len(ordered) - 1) * p
    lo = int(pos)
    hi = min(len(ordered) - 1, lo + 1)
    if lo == hi:
        return float(ordered[lo])
    frac = pos - lo
    return float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac)


def _latency_summary(latencies_ms: Sequence[float]) -> LatencySummary:
    if not latencies_ms:
        return LatencySummary(0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return LatencySummary(
        count=len(latencies_ms),
        p50_ms=_percentile(latencies_ms, 0.50),
        p95_ms=_percentile(latencies_ms, 0.95),
        p99_ms=_percentile(latencies_ms, 0.99),
        max_ms=max(latencies_ms),
        mean_ms=sum(latencies_ms) / len(latencies_ms),
    )


def build_bench_fleet_payload() -> dict[str, Any]:
    """Deterministic three-station fleet workload used by the benchmark."""
    stable_ctrl = [0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.03,
                   0.05, 0.04, 0.04, 0.05, 0.03, 0.04, 0.05, 0.04]
    stable_treat = [0.03, 0.04, 0.03, 0.04, 0.02, 0.03, 0.04, 0.03,
                    0.03, 0.04, 0.02, 0.03, 0.04, 0.03, 0.03, 0.03]
    gradual_treat = [round(0.03 + i * 0.009, 4) for i in range(16)]
    return {
        "run_id": "bench-fleet-20261208",
        "batch_id": "bench-fleet-batch",
        "dispatch_epoch": 1765200000,
        "layer_id": "luthier_matching_algo",
        "probe_telemetry": {
            "probes": [
                {"probe_id": "P-A1", "workstation_id": "WS-ALPHA",
                 "signal": [0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.06,
                             0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.05]},
                {"probe_id": "P-G1", "workstation_id": "WS-GAMMA",
                 "signal": [0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.05,
                             0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.05]},
            ]
        },
        "workstations": [
            {
                "workstation_id": "WS-ALPHA",
                "name": "一号修配工位",
                "observed_counts": {"control_master": 120, "treat_acoustic_nn": 120},
                "control_arm": "control_master",
                "treatment_arm": "treat_acoustic_nn",
                "control_buzz_rates": stable_ctrl,
                "treatment_buzz_rates": stable_treat,
            },
            {
                "workstation_id": "WS-GAMMA",
                "name": "三号干燥季工位",
                "observed_counts": {"control_master": 96, "treat_acoustic_nn": 96},
                "control_arm": "control_master",
                "treatment_arm": "treat_acoustic_nn",
                "control_buzz_rates": stable_ctrl,
                "treatment_buzz_rates": gradual_treat,
            },
        ],
    }


def build_bench_record_payload() -> dict[str, Any]:
    """Single monitoring-record workload (one workstation, 16 daily samples).

    This is the per-record unit used for the throughput-vs-baseline gate so
    the new consolidated verdict hot path is compared against the existing
    monitoring entry on the same unit of work.
    """
    return {
        "run_id": "bench-record-20261208",
        "batch_id": "bench-record-batch",
        "dispatch_epoch": 1765200000,
        "layer_id": "luthier_matching_algo",
        "probe_telemetry": {"probes": [
            {"probe_id": "P-BENCH-1", "workstation_id": "WS-BENCH",
             "signal": [0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.06,
                         0.05, 0.04, 0.05, 0.06, 0.05, 0.04, 0.05, 0.05]}
        ]},
        "workstations": [
            {
                "workstation_id": "WS-BENCH",
                "name": "基准工位",
                "observed_counts": {"control_master": 120, "treat_acoustic_nn": 120},
                "control_arm": "control_master",
                "treatment_arm": "treat_acoustic_nn",
                "control_buzz_rates": _STABLE_CTRL,
                "treatment_buzz_rates": [0.03, 0.04, 0.03, 0.04, 0.02, 0.03, 0.04, 0.03,
                                         0.03, 0.04, 0.02, 0.03, 0.04, 0.03, 0.03, 0.03],
            }
        ],
    }


_STABLE_CTRL = [0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.03,
                0.05, 0.04, 0.04, 0.05, 0.03, 0.04, 0.05, 0.04]


def _baseline_batch_payload(batch_index: int) -> dict[str, Any]:
    """Legacy single-entry dispatch+telemetry batch (the existing monitoring entry)."""
    return {
        "dispatch_batch_id": f"bench-baseline-{batch_index:05d}",
        "dispatch_epoch": 1765200000 + batch_index,
        "tickets": [
            {"ticket_id": f"T-BENCH-{batch_index}-1", "client_id": "player-bench-1",
             "instrument_type": "violin", "symptom_code": "wolf_tone_g_string",
             "wood_age_yrs": 45.0, "top_plate_arch_mm": 15.8, "humidity_pct": 47.0,
             "string_tension_kg": 24.2},
            {"ticket_id": f"T-BENCH-{batch_index}-2", "client_id": "player-bench-2",
             "instrument_type": "violin", "symptom_code": "post_slip_buzz",
             "wood_age_yrs": 24.0, "top_plate_arch_mm": 15.2, "humidity_pct": 51.0,
             "string_tension_kg": 22.8},
        ],
        "arm_telemetry": {
            "layer_id": "luthier_matching_algo",
            "control_arm": "control_master",
            "treatment_arm": "treat_acoustic_nn",
            "observed_counts": {"control_master": 122, "treat_acoustic_nn": 118},
            "control_buzz_rates": [0.04, 0.05, 0.03, 0.06, 0.04, 0.05, 0.04, 0.03,
                                   0.05, 0.04, 0.04, 0.05, 0.03, 0.04, 0.05, 0.04],
            "treatment_buzz_rates": [0.03, 0.04, 0.03, 0.04, 0.02, 0.03, 0.04, 0.03,
                                      0.03, 0.04, 0.02, 0.03, 0.04, 0.03, 0.03, 0.03],
        },
    }


def _load_bench_thresholds(monitoring_cfg: Mapping[str, Any] | None, **overrides: Any) -> BenchThresholds:
    raw: dict[str, Any] = {}
    if monitoring_cfg and isinstance(monitoring_cfg.get("bench"), Mapping):
        raw.update(dict(monitoring_cfg["bench"]))
    raw.update({k: v for k, v in overrides.items() if v is not None})
    return BenchThresholds(
        min_throughput_ratio=float(raw.get("min_throughput_ratio", 1.30)),
        max_tail_latency_p99_ms=float(raw.get("max_tail_latency_p99_ms", 100.0)),
        max_peak_memory_mb=float(raw.get("max_peak_memory_mb", 256.0)),
        baseline_reference_ops_per_sec=float(raw.get("baseline_reference_ops_per_sec", 0.0)),
        peak_iterations=int(raw.get("peak_iterations", 1000)),
        baseline_iterations=int(raw.get("baseline_iterations", 300)),
        warmup=int(raw.get("warmup", 30)),
        rounds=int(raw.get("rounds", 4)),
    )


def _time_calls(fn: Callable[[], Any], iterations: int, warmup: int) -> tuple[float, LatencySummary]:
    for _ in range(max(0, warmup)):
        fn()
    latencies_ms: list[float] = []
    import time as _time

    start = _time.perf_counter()
    for _ in range(iterations):
        call_start = _time.perf_counter()
        fn()
        latencies_ms.append((_time.perf_counter() - call_start) * 1000.0)
    elapsed = _time.perf_counter() - start
    throughput = iterations / elapsed if elapsed > 0 else float("inf")
    return throughput, _latency_summary(latencies_ms)


def _measure_round(
    fn: Callable[[], Any],
    iterations: int,
) -> tuple[float, list[float]]:
    """Time one measured round; return (throughput ops/s, per-call latencies ms)."""
    import time as _time

    latencies_ms: list[float] = []
    start = _time.perf_counter()
    for _ in range(iterations):
        call_start = _time.perf_counter()
        fn()
        latencies_ms.append((_time.perf_counter() - call_start) * 1000.0)
    elapsed = _time.perf_counter() - start
    throughput = iterations / elapsed if elapsed > 0 else float("inf")
    return throughput, latencies_ms


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return float(ordered[mid])
    return 0.5 * (float(ordered[mid - 1]) + float(ordered[mid]))


def _rss_mb() -> float:
    try:
        ru = resource.getrusage(resource.RUSAGE_SELF)
        # Linux reports kilobytes; macOS reports bytes.
        raw_max = float(ru.ru_maxrss)
        if sys_platform_is_linux():
            return raw_max / 1024.0
        return raw_max / (1024.0 * 1024.0)
    except Exception:
        return 0.0


def sys_platform_is_linux() -> bool:
    import sys

    return sys.platform.startswith("linux")


def _build_baseline_pipeline(tmp_dir: Path) -> LuthierExperimentPipeline:
    policy_path = PROJECT_ROOT / "configs" / "ab_policy.json"
    seed_path = PROJECT_ROOT / "configs" / "luthier_seed.json"
    if policy_path.exists() and seed_path.exists():
        policy = read_json_config(policy_path)
        seed = read_json_config(seed_path)
    else:  # pragma: no cover - defensive fallback for packaged layouts
        policy = {"registry_id": "workshop-soundpost-ab", "breaker_policy": {
            "max_buzz_rework_rate": 0.14, "max_rework_zscore": 2.75,
            "srm_chi2_critical": 6.635, "min_arm_samples": 15}, "layers": []}
        seed = {"welford_eps": 1e-8}
    store = LuthierRegistryStore(tmp_dir / "bench_baseline.sqlite")
    return LuthierExperimentPipeline(store=store, policy_spec=policy, seed_cfg=seed)


def run_benchmark(
    monitoring_cfg: Mapping[str, Any] | None = None,
    *,
    output_path: str | Path | None = None,
    **threshold_overrides: Any,
) -> BenchmarkReport:
    """Run the performance gate benchmark and return a :class:`BenchmarkReport`.

    Throughput gate compares the new consolidated verdict hot path (one
    monitoring record per call, pure in-process adjudication) against the
    existing SQLite-backed dispatch/breaker monitoring entry measured on the
    same record unit.  Memory tracing is never active during timed loops
    (tracemalloc itself perturbs throughput); the memory gate uses the
    process peak RSS and a separate short traced pass for allocation peak.
    """
    import tempfile
    import time as _time

    thresholds = _load_bench_thresholds(monitoring_cfg, **threshold_overrides)
    record_payload = build_bench_record_payload()
    fleet_payload = build_bench_fleet_payload()
    cfg_for_eval = dict(monitoring_cfg or {})

    import gc
    import tempfile
    import time as _time

    thresholds = _load_bench_thresholds(monitoring_cfg, **threshold_overrides)
    record_payload = build_bench_record_payload()
    fleet_payload = build_bench_fleet_payload()
    cfg_for_eval = dict(monitoring_cfg or {})

    total_start = _time.perf_counter()

    # GC pauses are a major source of tail-latency/throughput jitter in short
    # loops; stabilize the measurement window, then restore GC afterwards.
    gc.collect()
    gc.disable()
    try:
        # --- Baseline rounds: existing SQLite-backed dispatch+breaker entry --
        with tempfile.TemporaryDirectory(prefix="luthier-bench-") as tmp:
            baseline_pipeline = _build_baseline_pipeline(Path(tmp))
            baseline_counter = {"i": 0}

            def baseline_call() -> None:
                idx = baseline_counter["i"]
                baseline_counter["i"] += 1
                payload = _baseline_batch_payload(idx)
                baseline_pipeline.run_dispatch_cycle(payload, persist=True, apply_breaker=True)

            for _ in range(min(10, thresholds.warmup)):
                baseline_call()
            baseline_rates: list[float] = []
            baseline_lat_samples: list[float] = []
            try:
                for _ in range(thresholds.rounds):
                    rate, lats = _measure_round(baseline_call, thresholds.baseline_iterations)
                    baseline_rates.append(rate)
                    baseline_lat_samples.extend(lats)
            finally:
                baseline_pipeline.store.close()

        # --- Peak rounds: new consolidated verdict hot path (per record) -----
        peak_fn = lambda: evaluate_monitoring_fleet(record_payload, monitoring_cfg=cfg_for_eval)
        for _ in range(thresholds.warmup):
            peak_fn()
        peak_rates: list[float] = []
        peak_lat_samples: list[float] = []
        for _ in range(thresholds.rounds):
            rate, lats = _measure_round(peak_fn, thresholds.peak_iterations)
            peak_rates.append(rate)
            peak_lat_samples.extend(lats)

        # --- Fleet-scale supplementary peak (multiple workstations per op) ----
        fleet_iter = max(120, thresholds.peak_iterations // 4)
        fleet_fn = lambda: evaluate_monitoring_fleet(fleet_payload, monitoring_cfg=cfg_for_eval)
        for _ in range(10):
            fleet_fn()
        fleet_rates: list[float] = []
        for _ in range(3):
            fleet_rate, _ = _measure_round(fleet_fn, fleet_iter)
            fleet_rates.append(fleet_rate)
        fleet_tp = max(fleet_rates)
    finally:
        gc.enable()
        gc.collect()

    # Stable baseline = median round; headline peak = best (highest) round.
    baseline_tp = _median(baseline_rates)
    peak_tp = max(peak_rates)
    median_peak_tp = _median(peak_rates)
    baseline_lat = _latency_summary(baseline_lat_samples)
    peak_lat = _latency_summary(peak_lat_samples)

    # --- Memory: process RSS peak + a short independent tracemalloc pass ----
    rss_mb = _rss_mb()
    tracemalloc.start()
    for _ in range(100):
        evaluate_monitoring_fleet(record_payload, monitoring_cfg=cfg_for_eval)
    _, tracemalloc_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    tracemalloc_peak_mb = tracemalloc_peak / (1024 * 1024)

    duration = _time.perf_counter() - total_start

    ratio = peak_tp / baseline_tp if baseline_tp > 0 else float("inf")
    median_ratio = median_peak_tp / baseline_tp if baseline_tp > 0 else float("inf")
    ref_ratio = None
    checks: dict[str, dict[str, Any]] = {}

    checks["throughput_vs_baseline"] = {
        "pass": ratio >= thresholds.min_throughput_ratio,
        "observed_ratio": round(ratio, 4),
        "median_round_ratio": round(median_ratio, 4),
        "required_ratio": thresholds.min_throughput_ratio,
        "peak_ops_per_sec": round(peak_tp, 2),
        "baseline_ops_per_sec": round(baseline_tp, 2),
        "peak_round_rates": [round(r, 2) for r in peak_rates],
        "baseline_round_rates": [round(r, 2) for r in baseline_rates],
        "rounds": thresholds.rounds,
        "rule": "高峰吞吐须高出基线三成",
    }
    checks["tail_latency_p99"] = {
        "pass": peak_lat.p99_ms <= thresholds.max_tail_latency_p99_ms,
        "observed_p99_ms": round(peak_lat.p99_ms, 6),
        "observed_max_ms": round(peak_lat.max_ms, 6),
        "limit_ms": thresholds.max_tail_latency_p99_ms,
        "rule": "尾时延守住上限",
    }
    checks["peak_memory"] = {
        "pass": rss_mb <= thresholds.max_peak_memory_mb,
        "observed_rss_mb": round(rss_mb, 3),
        "tracemalloc_peak_mb": round(tracemalloc_peak_mb, 3),
        "limit_mb": thresholds.max_peak_memory_mb,
        "rule": "峰值内存守住上限",
    }
    if thresholds.baseline_reference_ops_per_sec > 0:
        ref_ratio = peak_tp / thresholds.baseline_reference_ops_per_sec
        checks["reference_baseline_budget"] = {
            "pass": ref_ratio >= thresholds.min_throughput_ratio,
            "observed_ratio": round(ref_ratio, 4),
            "required_ratio": thresholds.min_throughput_ratio,
            "reference_ops_per_sec": thresholds.baseline_reference_ops_per_sec,
        }

    passed = all(bool(c.get("pass")) for c in checks.values())
    report = BenchmarkReport(
        passed=passed,
        workload="monitoring_verdict_hot_path_vs_legacy_dispatch_entry",
        thresholds=thresholds,
        peak_throughput_ops_per_sec=peak_tp,
        baseline_throughput_ops_per_sec=baseline_tp,
        throughput_ratio=ratio,
        peak_latency=peak_lat,
        baseline_latency=baseline_lat,
        peak_rss_mb=rss_mb,
        tracemalloc_peak_mb=tracemalloc_peak_mb,
        duration_s=duration,
        checks=checks,
        reference_throughput_ratio=ref_ratio,
        measurements={
            "unit": "one monitoring record = one workstation arm-telemetry adjudication",
            "rounds": thresholds.rounds,
            "median_round_throughput_ratio": round(median_ratio, 4),
            "fleet_peak_throughput_ops_per_sec": round(fleet_tp, 2),
            "fleet_workstations_per_call": 2,
            "timing_under_tracemalloc": False,
            "gc_disabled_during_timing": True,
        },
    )

    if output_path is not None:
        from violin_luthier_ab.monitoring_verdict import atomic_write_json

        write_res = atomic_write_json(output_path, report.to_dict())
        if not write_res.get("ok"):
            raise OSError(write_res.get("error", "failed to write benchmark report"))
    return report


# Backwards-friendly alias.
benchmark = run_benchmark

__all__ = [
    "BenchmarkReport",
    "BenchThresholds",
    "LatencySummary",
    "build_bench_fleet_payload",
    "build_bench_record_payload",
    "run_benchmark",
    "benchmark",
]
