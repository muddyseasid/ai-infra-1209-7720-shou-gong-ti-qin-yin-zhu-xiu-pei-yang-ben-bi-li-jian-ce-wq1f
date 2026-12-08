"""End-to-end integration tests across CLI, HTTP dispatch, sample data, and circuit-break propagation."""

import json
import tempfile
import unittest
from pathlib import Path

from violin_luthier_ab.cli import main as cli_main
from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.pipeline import LuthierExperimentPipeline, read_json_config
from violin_luthier_ab.server import build_http_pipeline, dispatch

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestEndToEndViolinLuthierAb(unittest.TestCase):
    def test_normal_dispatch_sample_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = LuthierRegistryStore(Path(tmpdir) / "ab_e2e.sqlite")
            try:
                pipeline = LuthierExperimentPipeline(
                    store=store,
                    policy_spec=read_json_config(PROJECT_ROOT / "configs" / "ab_policy.json"),
                    seed_cfg=read_json_config(PROJECT_ROOT / "configs" / "luthier_seed.json"),
                )
                sample = read_json_config(PROJECT_ROOT / "sample_data" / "repair_dispatch_normal.json")
                out = pipeline.run_dispatch_cycle(sample, persist=True, apply_breaker=True)

                self.assertEqual(out["routing"]["status_code"], "OK")
                self.assertEqual(len(out["oos_screening"]["ood_rejected"]), 0)
                self.assertEqual(out["ortho_matrix"]["status_code"], "OK")
                self.assertEqual(out["breaker"]["status_code"], "BREAKER_CLEAR")
                self.assertIsNotNone(out["ledger_receipt"])
            finally:
                store.close()

    def test_breaker_trip_invalidates_matrix_and_ledger(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = LuthierRegistryStore(Path(tmpdir) / "breaker.sqlite")
            try:
                pipeline = LuthierExperimentPipeline(
                    store=store,
                    policy_spec=read_json_config(PROJECT_ROOT / "configs" / "ab_policy.json"),
                    seed_cfg=read_json_config(PROJECT_ROOT / "configs" / "luthier_seed.json"),
                )
                normal = read_json_config(PROJECT_ROOT / "sample_data" / "repair_dispatch_normal.json")
                spike = read_json_config(PROJECT_ROOT / "sample_data" / "buzz_spike_degraded.json")

                before = pipeline.run_dispatch_cycle(normal, persist=True, apply_breaker=True)
                tripped_run = pipeline.run_dispatch_cycle(spike, persist=True, apply_breaker=True)
                after = pipeline.run_dispatch_cycle(normal, persist=True, apply_breaker=False)

                self.assertTrue(tripped_run["breaker"]["tripped"])
                self.assertNotEqual(before["edition"]["config_hash"], after["edition"]["config_hash"])
                # Tripped layer luthier_matching_algo must now force fallback_arm=control_master.
                l1_decisions = [
                    d for d in after["ortho_matrix"]["decisions"] if d["layer_id"] == "luthier_matching_algo"
                ]
                self.assertTrue(len(l1_decisions) > 0)
                self.assertTrue(all(d["tripped_fallback"] and d["assigned_arm"] == "control_master" for d in l1_decisions))
            finally:
                store.close()

    def test_rollout_conflict_sample_marks_overlapping_windows_and_arbitrates(self):
        store = LuthierRegistryStore(":memory:")
        try:
            pipeline = LuthierExperimentPipeline(
                store=store,
                policy_spec=read_json_config(PROJECT_ROOT / "configs" / "ab_policy.json"),
                seed_cfg=read_json_config(PROJECT_ROOT / "configs" / "luthier_seed.json"),
            )
            rollout = read_json_config(PROJECT_ROOT / "sample_data" / "experiment_rollout_conflict.json")
            pub = pipeline.publish_registry(rollout)
            self.assertEqual(pub["edition"]["revision"], 2)
            self.assertEqual(len(pub["edition"]["overlap_conflicts"]), 1)

            normal = read_json_config(PROJECT_ROOT / "sample_data" / "repair_dispatch_normal.json")
            out = pipeline.run_dispatch_cycle(normal, persist=True, apply_breaker=False)
            self.assertEqual(out["ortho_matrix"]["mutex_collisions"][0]["winning_layer"], "wolf_tone_mutex_guard")
        finally:
            store.close()

    def test_http_dispatch_routes_and_optimistic_conflict(self):
        store, pipeline = build_http_pipeline(":memory:")
        try:
            code, health = dispatch("GET", "/healthz", None, pipeline)
            self.assertEqual(code, 200)
            self.assertEqual(health["status"], "ok")

            code, routes = dispatch("GET", "/routes", None, pipeline)
            self.assertEqual(code, 200)
            self.assertGreaterEqual(len(routes["routes"]), 8)

            normal = read_json_config(PROJECT_ROOT / "sample_data" / "repair_dispatch_normal.json")
            code, routed = dispatch("POST", "/api/ab/route", normal, pipeline)
            self.assertEqual(code, 200)
            self.assertEqual(routed["ortho_matrix"]["status_code"], "OK")

            rollout = read_json_config(PROJECT_ROOT / "sample_data" / "experiment_rollout_conflict.json")
            code, _ = dispatch("POST", "/api/ab/registry/publish", rollout, pipeline)
            self.assertEqual(code, 200)
            # Re-submitting revision 1 must return HTTP 409 CONFLICT.
            code, err = dispatch("POST", "/api/ab/registry/publish", rollout, pipeline)
            self.assertEqual(code, 409)
            self.assertEqual(err["error"], "STALE_REGISTRY_REVISION")
        finally:
            store.close()

    def test_cli_demo_and_degraded_commands(self):
        self.assertEqual(cli_main(["demo"]), 0)
        self.assertEqual(cli_main(["degraded"]), 0)

    def test_cli_dump_ledger_creates_bundle_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = Path(tmpdir) / "cli_ab.sqlite"
            dump_file = Path(tmpdir) / "ab_bundle.json"
            sample_file = PROJECT_ROOT / "sample_data" / "repair_dispatch_normal.json"
            self.assertEqual(cli_main(["--db", str(db_file), "dispatch-ticket", "--input", str(sample_file)]), 0)
            self.assertEqual(cli_main(["--db", str(db_file), "dump-ledger", "--output", str(dump_file)]), 0)
            data = json.loads(dump_file.read_text(encoding="utf-8"))
            self.assertEqual(data["overview"]["total_receipts"], 1)
