"""Command-line entrypoint for violin_luthier_ab."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Sequence

from violin_luthier_ab.fault_replay import (
    replay_all_builtins,
    replay_input_file,
    replay_scenario,
    run_fuzz,
)
from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.monitoring_verdict import atomic_write_json
from violin_luthier_ab.performance_bench import run_benchmark
from violin_luthier_ab.pipeline import LuthierExperimentPipeline, read_json_config


def _project_base() -> Path:
    return Path(__file__).resolve().parents[2]


def _load_monitoring_cfg(monitoring_path: str | None = None) -> dict[str, Any]:
    base = _project_base()
    path = monitoring_path or os.environ.get("LUTHIER_MONITORING_POLICY_PATH")
    if not path:
        default_path = base / "configs" / "monitoring_policy.json"
        path = str(default_path) if default_path.exists() else None
    if path and Path(path).exists():
        return read_json_config(path)
    return {}


def _init_runtime(
    db_path: str,
    policy_path: str | None = None,
    seed_path: str | None = None,
    monitoring_path: str | None = None,
) -> tuple[LuthierRegistryStore, LuthierExperimentPipeline]:
    base = _project_base()
    pol = read_json_config(policy_path or base / "configs" / "ab_policy.json")
    seed = read_json_config(seed_path or base / "configs" / "luthier_seed.json")
    monitoring = _load_monitoring_cfg(monitoring_path)
    store = LuthierRegistryStore(db_path)
    return store, LuthierExperimentPipeline(
        store=store,
        policy_spec=pol,
        seed_cfg=seed,
        monitoring_cfg=monitoring,
    )


def execute_demo(pipeline: LuthierExperimentPipeline) -> dict[str, Any]:
    base = _project_base()
    normal_batch = read_json_config(base / "sample_data" / "repair_dispatch_normal.json")
    rollout = read_json_config(base / "sample_data" / "experiment_rollout_conflict.json")
    spike_batch = read_json_config(base / "sample_data" / "buzz_spike_degraded.json")

    first = pipeline.run_dispatch_cycle(normal_batch, persist=True, apply_breaker=True)
    rollout["expected_revision"] = int(pipeline.current_registry()["revision"])
    pub = pipeline.publish_registry(rollout)
    tripped = pipeline.run_dispatch_cycle(spike_batch, persist=True, apply_breaker=True)
    after_trip = pipeline.run_dispatch_cycle(normal_batch, persist=True, apply_breaker=False)
    return {
        "mode": "demo",
        "initial_hash": first["edition"]["config_hash"],
        "rollout_hash": pub["edition"]["config_hash"],
        "rollout_overlap_conflicts": pub["edition"]["overlap_conflicts"],
        "breaker_decision": tripped["breaker"],
        "post_trip_hash": after_trip["edition"]["config_hash"],
        "post_trip_decisions": after_trip["ortho_matrix"]["decisions"],
        "ledger_overview": pipeline.ledger_overview(),
    }


def execute_degraded(policy_path: str | None = None, seed_path: str | None = None) -> dict[str, Any]:
    base = _project_base()
    spike_batch = read_json_config(base / "sample_data" / "buzz_spike_degraded.json")
    with tempfile.TemporaryDirectory() as tmpdir:
        blocker_file = Path(tmpdir) / "readonly_blocker"
        blocker_file.write_text("file-blocker", encoding="utf-8")
        store, pipeline = _init_runtime(
            str(blocker_file / "nested.sqlite"),
            policy_path=policy_path,
            seed_path=seed_path,
        )
        try:
            outcome = pipeline.run_dispatch_cycle(spike_batch, persist=True, apply_breaker=True)
            export_res = pipeline.dump_ledger(blocker_file / "ab_ledger.json")
        finally:
            store.close()

    return {
        "mode": "degraded",
        "read_only_fallback": store.read_only_fallback,
        "fallback_diagnostic": store.fallback_diagnostic,
        "invalid_tickets": outcome["routing"]["invalid_tickets"],
        "ood_rejected": outcome["oos_screening"]["ood_rejected"],
        "welford_control_zero_variance": outcome["telemetry"]["control_stats"]["zero_variance"],
        "breaker_status": outcome["breaker"]["status_code"],
        "export_fallback": export_res,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Violin luthier A/B splitter & buzz breaker CLI")
    parser.add_argument("--db", default=os.environ.get("LUTHIER_AB_DB_PATH", ":memory:"))
    parser.add_argument("--policy", default=os.environ.get("LUTHIER_AB_POLICY_PATH"))
    parser.add_argument("--seed", default=os.environ.get("LUTHIER_SEED_PATH"))
    parser.add_argument(
        "--monitoring-policy",
        default=os.environ.get("LUTHIER_MONITORING_POLICY_PATH"),
        help="Monitoring/probe/noise/bench policy JSON (defaults to configs/monitoring_policy.json)",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run orthogonal routing, rollout overlap, and buzz breaker demo")
    sub.add_parser("degraded", help="Run OOD, NaN, constant-series, and non-writable path fallback demo")

    route_p = sub.add_parser("dispatch-ticket", help="Dispatch a batch JSON file")
    route_p.add_argument("--input", required=True)

    pub_p = sub.add_parser("publish-exp", help="Publish an experiment edition JSON file")
    pub_p.add_argument("--input", required=True)

    brk_p = sub.add_parser("check-breaker", help="Evaluate telemetry and breaker on a batch JSON file")
    brk_p.add_argument("--input", required=True)

    up_p = sub.add_parser("eval-uplift", help="Evaluate Welch uplift from JSON payload")
    up_p.add_argument("--input", required=True)

    dump_p = sub.add_parser("dump-ledger", help="Export A/B ledger bundle atomically")
    dump_p.add_argument("--output", required=True)

    run_p = sub.add_parser(
        "run",
        help="Run the monitoring entry: probe isolation, noise scale, verdict consolidation and readback",
    )
    run_p.add_argument("--input", required=True, help="Monitoring batch/scenario JSON file")
    run_p.add_argument("--output", help="Write the consolidated verdict record JSON here")
    run_p.add_argument("--book", help="Append the verdict to this cumulative verdict book JSON")
    run_p.add_argument(
        "--apply-breaker",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Apply STOP verdicts to the registry breaker (default: true)",
    )

    verdicts_p = sub.add_parser("verdicts", aliases=["read-verdicts"], help="Read back the verdict book or store records")
    verdicts_p.add_argument("--book", help="Verdict book JSON path (defaults to the --db store records)")
    verdicts_p.add_argument("--limit", type=int, default=50)

    bench_p = sub.add_parser("bench", help="Run throughput-vs-baseline, tail-latency and memory gates")
    bench_p.add_argument("--output", help="Write the benchmark report JSON here")
    bench_p.add_argument("--iterations", type=int, default=None, help="Peak-path iterations")
    bench_p.add_argument("--baseline-iterations", type=int, default=None)
    bench_p.add_argument("--min-ratio", type=float, default=None, help="Required peak/baseline ratio (default 1.30)")
    bench_p.add_argument("--max-p99-ms", type=float, default=None)
    bench_p.add_argument("--max-memory-mb", type=float, default=None)

    fuzz_p = sub.add_parser("fuzz", help="Seeded adversarial fuzzing of probe glitches, noise patterns and verdicts")
    fuzz_p.add_argument("--seed", type=int, default=20261208)
    fuzz_p.add_argument("--cases", type=int, default=120)
    fuzz_p.add_argument("--output", help="Write the fuzz report JSON here")

    replay_p = sub.add_parser("fault-replay", aliases=["replay"], help="Replay built-in or file-based fault scenarios")
    replay_p.add_argument("--input", help="Scenario/payload JSON file")
    replay_p.add_argument("--scenario", help="Built-in scenario id (see fault_replay.BUILTIN_SCENARIOS)")
    replay_p.add_argument("--output", help="Write the replay report JSON here")

    args = parser.parse_args(argv)
    monitoring_cfg = _load_monitoring_cfg(args.monitoring_policy)

    if args.command == "degraded":
        print(json.dumps(execute_degraded(args.policy, args.seed), ensure_ascii=False, indent=2))
        return 0

    if args.command == "bench":
        report = run_benchmark(
            monitoring_cfg,
            output_path=args.output,
            peak_iterations=args.iterations,
            baseline_iterations=args.baseline_iterations,
            min_throughput_ratio=args.min_ratio,
            max_tail_latency_p99_ms=args.max_p99_ms,
            max_peak_memory_mb=args.max_memory_mb,
        )
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0 if report.passed else 1

    if args.command == "fuzz":
        report = run_fuzz(seed=args.seed, cases=args.cases, monitoring_cfg=monitoring_cfg)
        if args.output:
            write_res = atomic_write_json(args.output, report)
            if not write_res.get("ok"):
                print(json.dumps(write_res, ensure_ascii=False, indent=2))
                return 1
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    if args.command == "fault-replay":
        if args.input:
            report = replay_input_file(args.input, monitoring_cfg=monitoring_cfg)
        elif args.scenario:
            report = replay_scenario(args.scenario, monitoring_cfg=monitoring_cfg)
        else:
            report = replay_all_builtins(monitoring_cfg=monitoring_cfg)
        if args.output:
            write_res = atomic_write_json(args.output, report)
            if not write_res.get("ok"):
                print(json.dumps(write_res, ensure_ascii=False, indent=2))
                return 1
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if "all_passed" in report:
            return 0 if report["all_passed"] else 1
        return 0 if report.get("ok", True) else 1

    store, pipeline = _init_runtime(args.db, args.policy, args.seed, args.monitoring_policy)
    try:
        if args.command == "demo":
            out = execute_demo(pipeline)
        elif args.command == "dispatch-ticket":
            out = pipeline.run_dispatch_cycle(read_json_config(args.input), persist=True, apply_breaker=False)
        elif args.command == "publish-exp":
            out = pipeline.publish_registry(read_json_config(args.input))
        elif args.command == "check-breaker":
            out = pipeline.run_dispatch_cycle(read_json_config(args.input), persist=True, apply_breaker=True)
        elif args.command == "eval-uplift":
            out = pipeline.evaluate_uplift_payload(read_json_config(args.input))
        elif args.command == "dump-ledger":
            out = pipeline.dump_ledger(args.output)
        elif args.command == "run":
            book_path = args.book
            if not book_path:
                default_book = monitoring_cfg.get("verdict_book_default")
                if default_book:
                    candidate = Path(str(default_book))
                    book_path = str(candidate if candidate.is_absolute() else _project_base() / candidate)
            out = pipeline.run_monitoring_verdict(
                read_json_config(args.input),
                book_path=book_path,
                output_path=args.output,
                apply_breaker=bool(args.apply_breaker),
            )
        elif args.command == "verdicts":
            if args.book:
                out = pipeline.read_verdict_book(args.book)
            else:
                out = {"records": pipeline.store.query_verdict_records(limit=args.limit)}
        else:
            parser.error(f"unknown command {args.command}")
            return 2
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
