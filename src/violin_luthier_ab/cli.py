"""Command-line entrypoint for violin_luthier_ab."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Sequence

from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.pipeline import LuthierExperimentPipeline, read_json_config


def _project_base() -> Path:
    return Path(__file__).resolve().parents[2]


def _init_runtime(
    db_path: str,
    policy_path: str | None = None,
    seed_path: str | None = None,
) -> tuple[LuthierRegistryStore, LuthierExperimentPipeline]:
    base = _project_base()
    pol = read_json_config(policy_path or base / "configs" / "ab_policy.json")
    seed = read_json_config(seed_path or base / "configs" / "luthier_seed.json")
    store = LuthierRegistryStore(db_path)
    return store, LuthierExperimentPipeline(store=store, policy_spec=pol, seed_cfg=seed)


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

    args = parser.parse_args(argv)
    if args.command == "degraded":
        print(json.dumps(execute_degraded(args.policy, args.seed), ensure_ascii=False, indent=2))
        return 0

    store, pipeline = _init_runtime(args.db, args.policy, args.seed)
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
        else:
            parser.error(f"unknown command {args.command}")
            return 2
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
