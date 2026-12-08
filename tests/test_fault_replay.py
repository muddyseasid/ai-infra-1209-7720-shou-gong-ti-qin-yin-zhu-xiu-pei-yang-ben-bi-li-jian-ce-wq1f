"""Tests for deterministic fault replay scenarios and seeded fuzz invariants."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from violin_luthier_ab.cli import main as cli_main
from violin_luthier_ab.fault_replay import (
    BUILTIN_SCENARIOS,
    replay_all_builtins,
    replay_input_file,
    replay_scenario,
    run_fuzz,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE = PROJECT_ROOT / "sample_data"


class TestBuiltinFaultScenarios(unittest.TestCase):
    def test_all_builtin_scenarios_satisfy_expectations(self):
        report = replay_all_builtins()
        self.assertEqual(report["failed"], 0, msg=json.dumps(report, ensure_ascii=False, indent=2))
        self.assertTrue(report["all_passed"])
        self.assertEqual(report["total"], len(BUILTIN_SCENARIOS))

    def test_each_named_scenario_replays(self):
        for scenario_id in BUILTIN_SCENARIOS:
            report = replay_scenario(scenario_id)
            self.assertTrue(report["ok"], msg=f"{scenario_id}: {report['checks']}")

    def test_probe_glitch_scenario_isolates_and_keeps_others(self):
        report = replay_scenario("probe_glitch_isolation")
        self.assertEqual(report["verdict"]["disposition"], "STOP_REPAIR")
        self.assertEqual(report["station_dispositions"]["WS-BETA"]["status"], "ISOLATED")
        self.assertEqual(report["station_dispositions"]["WS-ALPHA"]["disposition"], "RELEASE")
        self.assertEqual(report["station_dispositions"]["WS-GAMMA"]["disposition"], "STOP_REPAIR")

    def test_zero_zero_scenario_never_release(self):
        for sid in ("zero_zero_pending_with_prior", "zero_zero_pending_no_prior"):
            report = replay_scenario(sid)
            self.assertEqual(report["verdict"]["disposition"], "PENDING_REVIEW")
            self.assertFalse(report["verdict"]["release_evidence"])
        with_prior = replay_scenario("zero_zero_pending_with_prior")
        self.assertEqual(with_prior["verdict"]["preserved_disposition"], "STOP_REPAIR")

    def test_replay_sample_bundle_file(self):
        report = replay_input_file(SAMPLE / "fault_replay_scenarios.json")
        self.assertTrue(report["all_passed"])
        self.assertEqual(report["failed"], 0)

    def test_replay_single_sample_payload_file(self):
        report = replay_input_file(SAMPLE / "noise_burst_heavy_suppress.json")
        self.assertEqual(report["verdict"]["disposition"], "RELEASE")
        self.assertTrue(report["ok"])


class TestFuzzInvariants(unittest.TestCase):
    def test_seeded_fuzz_is_clean_and_deterministic(self):
        report = run_fuzz(seed=424242, cases=60)
        self.assertTrue(report["ok"], msg=json.dumps(report["violations"], ensure_ascii=False, indent=2))
        self.assertEqual(report["violation_count"], 0)
        self.assertTrue(report["deterministic_replay"])
        self.assertEqual(sum(report["disposition_totals"].values()), 60)

    def test_fuzz_report_is_json_serializable(self):
        report = run_fuzz(seed=7, cases=12)
        blob = json.dumps(report, ensure_ascii=False)
        self.assertIn("fuzz", blob)

    def test_cli_fuzz_and_fault_replay_exit_zero(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["fuzz", "--seed", "123", "--cases", "20"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc = cli_main(["fault-replay", "--scenario", "seasonal_gradual_tide"])
        self.assertEqual(rc, 0)
        replay = json.loads(buf2.getvalue())
        self.assertTrue(replay["ok"])
        self.assertEqual(replay["verdict"]["disposition"], "STOP_REPAIR")

    def test_cli_fault_replay_file_with_output(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "replay.json"
            rc = cli_main([
                "fault-replay", "--input", str(SAMPLE / "probe_glitch_workstations.json"),
                "--output", str(out),
            ])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["verdict"]["disposition"], "STOP_REPAIR")


if __name__ == "__main__":
    unittest.main()
