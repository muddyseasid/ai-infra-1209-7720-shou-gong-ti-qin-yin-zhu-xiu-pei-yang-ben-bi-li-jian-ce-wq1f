"""Tests for consolidated stop/release verdict book, zero-zero hold, and wiring."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from violin_luthier_ab.cli import main as cli_main
from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.monitoring_verdict import (
    DISPOSITION_PENDING_REVIEW,
    DISPOSITION_RELEASE,
    DISPOSITION_STOP_REPAIR,
    VerdictBook,
    evaluate_monitoring_fleet,
    load_verdict_book,
)
from violin_luthier_ab.pipeline import LuthierExperimentPipeline, read_json_config

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE = PROJECT_ROOT / "sample_data"


def _station_payload(treat, ctrl=None, *, counts=None, prior=None, probes=None):
    ctrl = ctrl or [0.04, 0.05, 0.04, 0.05, 0.04, 0.05, 0.04, 0.03,
                    0.05, 0.04, 0.04, 0.05, 0.03, 0.04, 0.05, 0.04]
    payload = {
        "run_id": "unit-run",
        "batch_id": "unit-batch",
        "dispatch_epoch": 1765200000,
        "layer_id": "luthier_matching_algo",
        "workstations": [
            {
                "workstation_id": "WS-UNIT",
                "observed_counts": counts or {"control_master": 100, "treat_acoustic_nn": 100},
                "control_arm": "control_master",
                "treatment_arm": "treat_acoustic_nn",
                "control_buzz_rates": ctrl,
                "treatment_buzz_rates": treat,
            }
        ],
    }
    if prior:
        payload["prior_conclusion"] = prior
    if probes:
        payload["probe_telemetry"] = {"probes": probes}
    return payload


class TestVerdictAdjudicationRules(unittest.TestCase):
    def test_healthy_clear_counterpart_is_release_evidence(self):
        treat = [0.03, 0.04, 0.03, 0.04, 0.02, 0.03, 0.04, 0.03,
                 0.03, 0.04, 0.02, 0.03, 0.04, 0.03, 0.03, 0.03]
        result = evaluate_monitoring_fleet(_station_payload(treat))
        verdict = result.bundle["verdict"]
        self.assertEqual(verdict["disposition"], DISPOSITION_RELEASE)
        self.assertTrue(verdict["release_evidence"])
        self.assertFalse(verdict["review_required"])
        self.assertEqual(verdict["hold_reason_code"], None)
        self.assertEqual(result.bundle["stations"][0]["verdict"]["disposition"], DISPOSITION_RELEASE)

    def test_all_zero_zero_variance_is_pending_and_never_release(self):
        payload = _station_payload([0.0] * 16, ctrl=[0.0] * 16)
        result = evaluate_monitoring_fleet(payload)
        verdict = result.bundle["verdict"]
        self.assertEqual(verdict["disposition"], DISPOSITION_PENDING_REVIEW)
        self.assertFalse(verdict["release_evidence"])
        self.assertTrue(verdict["review_required"])
        self.assertTrue(verdict["zero_zero_variance"])
        self.assertEqual(verdict["hold_reason_code"], "ZERO_ZERO_VARIANCE_HOLD")
        # The child station record carries the same rule.
        child = result.bundle["stations"][0]["verdict"]
        self.assertEqual(child["disposition"], DISPOSITION_PENDING_REVIEW)
        self.assertFalse(child["release_evidence"])

    def test_zero_zero_preserves_explicit_prior_stop(self):
        payload = _station_payload([0.0] * 16, ctrl=[0.0] * 16, prior="STOP_REPAIR")
        verdict = evaluate_monitoring_fleet(payload).bundle["verdict"]
        self.assertEqual(verdict["disposition"], DISPOSITION_PENDING_REVIEW)
        self.assertEqual(verdict["preserved_disposition"], DISPOSITION_STOP_REPAIR)
        self.assertEqual(verdict["preserved_label"], "停修")

    def test_zero_zero_without_prior_has_no_preserved_conclusion(self):
        verdict = evaluate_monitoring_fleet(_station_payload([0.0] * 16, ctrl=[0.0] * 16)).bundle["verdict"]
        self.assertIsNone(verdict["preserved_disposition"])

    def test_gradual_tide_drives_stop_even_under_light_noise_scale(self):
        gradual = [round(0.03 + i * 0.01, 4) for i in range(16)]
        result = evaluate_monitoring_fleet(_station_payload(gradual))
        verdict = result.bundle["verdict"]
        self.assertEqual(verdict["disposition"], DISPOSITION_STOP_REPAIR)
        self.assertTrue(verdict["breaker_tripped"])
        self.assertFalse(verdict["release_evidence"])
        self.assertEqual(verdict["noise_scale_code"], "LIGHT")
        self.assertIsNotNone(verdict["noise_basis_hash"])
        self.assertIsNotNone(result.binding_telemetry)
        self.assertEqual(result.binding_station_id, "WS-UNIT")

    def test_breaker_trip_takes_precedence_over_zero_zero_uplift(self):
        # All-zero rates but severely imbalanced counts -> SRM rule still stops.
        payload = _station_payload(
            [0.0] * 16,
            ctrl=[0.0] * 16,
            counts={"control_master": 180, "treat_acoustic_nn": 60},
        )
        verdict = evaluate_monitoring_fleet(payload).bundle["verdict"]
        self.assertEqual(verdict["disposition"], DISPOSITION_STOP_REPAIR)
        self.assertEqual(verdict["winning_rule"], "SRM_CHI2_BREACH")

    def test_probe_glitch_isolates_station_and_other_stations_still_judged(self):
        payload = read_json_config(SAMPLE / "probe_glitch_workstations.json")
        result = evaluate_monitoring_fleet(payload)
        bundle = result.bundle
        verdict = bundle["verdict"]
        self.assertEqual(verdict["disposition"], DISPOSITION_STOP_REPAIR)
        self.assertEqual(verdict["isolated_workstation_ids"], ["WS-BETA"])
        self.assertEqual(set(verdict["active_workstation_ids"]), {"WS-ALPHA", "WS-GAMMA"})
        stations = {st["workstation_id"]: st for st in bundle["stations"]}
        self.assertEqual(stations["WS-BETA"]["status"], "ISOLATED")
        self.assertEqual(stations["WS-BETA"]["verdict"]["hold_reason_code"], "PROBE_GLITCH_ISOLATION")
        self.assertEqual(stations["WS-ALPHA"]["status"], "ACTIVE")
        self.assertEqual(stations["WS-ALPHA"]["verdict"]["disposition"], DISPOSITION_RELEASE)
        self.assertEqual(stations["WS-GAMMA"]["verdict"]["disposition"], DISPOSITION_STOP_REPAIR)
        self.assertEqual(stations["WS-GAMMA"]["noise"]["applied_scale"], "LIGHT")

    def test_burst_pop_heavy_suppression_yields_release_with_raw_trip_evidence(self):
        payload = read_json_config(SAMPLE / "noise_burst_heavy_suppress.json")
        bundle = evaluate_monitoring_fleet(payload).bundle
        verdict = bundle["verdict"]
        self.assertEqual(verdict["disposition"], DISPOSITION_RELEASE)
        self.assertTrue(verdict["release_evidence"])
        self.assertEqual(verdict["noise_scale_code"], "HEAVY")
        station = bundle["stations"][0]
        self.assertTrue(station["raw_breaker"]["tripped"])
        self.assertFalse(station["cleaned_breaker"]["tripped"])
        # The review basis retains both raw and cleaned outcomes.
        self.assertIsNotNone(station["noise"]["treatment_decision"]["basis_hash"])


class TestVerdictBookReadback(unittest.TestCase):
    def test_book_append_read_summary_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            book_path = Path(td) / "book.json"
            self.assertFalse(book_path.exists())
            book = VerdictBook(book_path)
            self.assertEqual(book.read()["records"], [])

            result = evaluate_monitoring_fleet(
                _station_payload([0.0] * 16, ctrl=[0.0] * 16, prior="STOP_REPAIR")
            )
            rec = result.bundle["verdict"]
            write = book.append(rec)
            self.assertTrue(write["ok"])
            self.assertTrue(book_path.exists())

            read_back = load_verdict_book(book_path)
            self.assertEqual(len(read_back["records"]), 1)
            self.assertEqual(read_back["summary"]["pending_review"], 1)
            self.assertEqual(read_back["records"][0]["verdict_id"], rec["verdict_id"])
            self.assertEqual(read_back["records"][0]["preserved_disposition"], "STOP_REPAIR")

            latest = book.latest_for_layer("luthier_matching_algo")
            self.assertIsNotNone(latest)
            self.assertEqual(latest["disposition"], DISPOSITION_PENDING_REVIEW)

            # Appending a second record updates the summary atomically.
            healthy = evaluate_monitoring_fleet(
                _station_payload([0.03, 0.04] * 8)
            ).bundle["verdict"]
            book.append(healthy)
            data = json.loads(book_path.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["total"], 2)
            self.assertEqual(data["summary"]["release"], 1)

    def test_corrupt_book_raises(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.json"
            path.write_text('{"records": "nope"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_verdict_book(path)


class TestPipelineVerdictIntegration(unittest.TestCase):
    def _pipeline(self, td: str):
        store = LuthierRegistryStore(Path(td) / "verdicts.sqlite")
        pipeline = LuthierExperimentPipeline(
            store=store,
            policy_spec=read_json_config(PROJECT_ROOT / "configs" / "ab_policy.json"),
            seed_cfg=read_json_config(PROJECT_ROOT / "configs" / "luthier_seed.json"),
            monitoring_cfg=read_json_config(PROJECT_ROOT / "configs" / "monitoring_policy.json"),
        )
        return store, pipeline

    def test_run_persists_store_book_output_and_applies_stop(self):
        with tempfile.TemporaryDirectory() as td:
            store, pipeline = self._pipeline(td)
            try:
                book = Path(td) / "book.json"
                out = Path(td) / "verdict.json"
                fleet = read_json_config(SAMPLE / "probe_glitch_workstations.json")
                bundle = pipeline.run_monitoring_verdict(
                    fleet, book_path=book, output_path=out, apply_breaker=True
                )
                self.assertEqual(bundle["verdict"]["disposition"], DISPOSITION_STOP_REPAIR)
                self.assertTrue(bundle["registry_commit"]["tripped"])
                self.assertEqual(bundle["registry_commit"]["binding_station_id"], "WS-GAMMA")
                # Registry revision advanced and hash rotated.
                self.assertEqual(bundle["edition_after"]["revision"], 2)
                # Output artifact is the single verdict record and is readable.
                on_disk = json.loads(out.read_text(encoding="utf-8"))
                self.assertEqual(on_disk["disposition"], DISPOSITION_STOP_REPAIR)
                self.assertEqual(on_disk["verdict_id"], bundle["verdict"]["verdict_id"])
                # Book + SQLite both hold the consolidated record.
                self.assertEqual(len(json.loads(book.read_text())["records"]), 1)
                rows = store.query_verdict_records(limit=10)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["disposition"], DISPOSITION_STOP_REPAIR)
            finally:
                store.close()

    def test_zero_zero_cycle_preserves_book_prior_and_does_not_trip(self):
        with tempfile.TemporaryDirectory() as td:
            store, pipeline = self._pipeline(td)
            try:
                book = Path(td) / "book.json"
                fleet = read_json_config(SAMPLE / "probe_glitch_workstations.json")
                first = pipeline.run_monitoring_verdict(fleet, book_path=book)
                rev_after_stop = first["edition_after"]["revision"]
                self.assertEqual(rev_after_stop, 2)

                zz = read_json_config(SAMPLE / "monitoring_zero_zero_pending.json")
                zz.pop("prior_conclusion", None)  # rely on book/store prior resolution
                zz["run_id"] = "cross-zero-zero"
                second = pipeline.run_monitoring_verdict(zz, book_path=book)
                verdict = second["verdict"]
                self.assertEqual(verdict["disposition"], DISPOSITION_PENDING_REVIEW)
                self.assertFalse(verdict["release_evidence"])
                self.assertEqual(verdict["preserved_disposition"], DISPOSITION_STOP_REPAIR)
                # A hold must not mutate the registry breaker.
                self.assertEqual(second["edition_after"]["revision"], rev_after_stop)
                self.assertIsNone(second["registry_commit"])
                # Book readback shows both conclusions in order.
                book_data = pipeline.read_verdict_book(book)
                self.assertEqual([r["disposition"] for r in book_data["records"]],
                                 [DISPOSITION_STOP_REPAIR, DISPOSITION_PENDING_REVIEW])
                # The zero-zero record is persisted in SQLite too.
                rows = store.query_verdict_records(limit=10)
                self.assertEqual(len(rows), 2)
            finally:
                store.close()

    def test_release_cycle_writes_release_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            store, pipeline = self._pipeline(td)
            try:
                healthy = read_json_config(SAMPLE / "repair_dispatch_normal.json")
                # The normal sample is a dispatch batch with arm_telemetry; the
                # verdict entry accepts the aggregate arm_telemetry shape too.
                bundle = pipeline.run_monitoring_verdict(healthy, apply_breaker=False)
                self.assertEqual(bundle["verdict"]["disposition"], DISPOSITION_RELEASE)
                self.assertTrue(bundle["verdict"]["release_evidence"])
            finally:
                store.close()


class TestVerdictCli(unittest.TestCase):
    def test_cli_run_and_verdicts_readback(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "cli.sqlite"
            book = Path(td) / "cli_book.json"
            out = Path(td) / "cli_verdict.json"
            sample = SAMPLE / "monitoring_zero_zero_pending.json"
            rc = cli_main([
                "--db", str(db), "run", "--input", str(sample),
                "--book", str(book), "--output", str(out),
            ])
            self.assertEqual(rc, 0)
            verdict = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(verdict["disposition"], DISPOSITION_PENDING_REVIEW)
            self.assertFalse(verdict["release_evidence"])
            self.assertEqual(verdict["preserved_disposition"], "STOP_REPAIR")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["--db", str(db), "verdicts", "--book", str(book)])
            self.assertEqual(rc, 0)
            book_json = json.loads(buf.getvalue())
            self.assertEqual(book_json["summary"]["total"], 1)
            self.assertEqual(book_json["records"][0]["disposition"], DISPOSITION_PENDING_REVIEW)

    def test_cli_run_fleet_sample_exits_zero(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "fleet.sqlite"
            book = Path(td) / "fleet_book.json"
            rc = cli_main([
                "--db", str(db), "run", "--input",
                str(SAMPLE / "probe_glitch_workstations.json"),
                "--book", str(book),
            ])
            self.assertEqual(rc, 0)
            self.assertTrue(book.exists())


if __name__ == "__main__":
    unittest.main()
