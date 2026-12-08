"""Tests for pickup-probe glitch detection and probe/workstation isolation."""

import unittest

from violin_luthier_ab.probe_workstation_guard import (
    detect_probe_glitches,
    evaluate_probe_fleet,
    extract_probe_signals,
)


def _healthy(n: int = 16, base: float = 0.05) -> list[float]:
    return [base + (0.01 if i % 2 else -0.005) for i in range(n)]


class TestProbeGlitchDetection(unittest.TestCase):
    def test_detects_single_sudden_spike(self):
        series = _healthy()
        series[7] = 1.25
        hit = detect_probe_glitches(
            {"probe_id": "P1", "workstation_id": "WS1", "signal": series}
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit.probe_id, "P1")
        self.assertEqual(hit.workstation_id, "WS1")
        self.assertIn(7, hit.indices)
        self.assertEqual(hit.peak_index, 7)
        self.assertGreater(hit.max_robust_z, 20.0)
        self.assertEqual(hit.severity, "SEVERE_GLITCH")

    def test_constant_baseline_with_one_hard_glitch(self):
        probe = {"probe_id": "P", "workstation_id": "W", "signal": [0.05] * 15 + [1.2]}
        hit = detect_probe_glitches(probe)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.indices, (15,))

    def test_healthy_jitter_and_zero_series_not_flagged(self):
        self.assertIsNone(
            detect_probe_glitches({"probe_id": "P", "workstation_id": "W", "signal": _healthy()})
        )
        self.assertIsNone(
            detect_probe_glitches({"probe_id": "P", "workstation_id": "W", "signal": [0.0] * 12})
        )
        # A gradual ramp is trend, not a transient glitch.
        ramp = [0.03 + i * 0.01 for i in range(16)]
        self.assertIsNone(
            detect_probe_glitches({"probe_id": "P", "workstation_id": "W", "signal": ramp})
        )

    def test_short_series_returns_no_hit(self):
        self.assertIsNone(
            detect_probe_glitches({"probe_id": "P", "workstation_id": "W", "signal": [0.05, 0.9]})
        )

    def test_non_finite_signal_raises(self):
        with self.assertRaises(ValueError):
            detect_probe_glitches({"probe_id": "P", "workstation_id": "W", "signal": [0.05, float("nan")]})


class TestProbeFleetIsolation(unittest.TestCase):
    def _fleet_payload(self):
        return {
            "probe_telemetry": {
                "probes": [
                    {"probe_id": "P-A", "workstation_id": "WS-ALPHA", "signal": _healthy()},
                    {"probe_id": "P-B", "workstation_id": "WS-BETA", "signal": _healthy() + []},
                    {"probe_id": "P-C", "workstation_id": "WS-GAMMA", "signal": _healthy()},
                ]
            },
            "workstations": [
                {"workstation_id": "WS-ALPHA", "probes": [{"probe_id": "P-A", "signal": _healthy()}]},
                {"workstation_id": "WS-BETA", "probes": [
                    {"probe_id": "P-B", "signal": _healthy()[:7] + [1.1] + _healthy()[8:]}
                ]},
                {"workstation_id": "WS-GAMMA", "probes": [{"probe_id": "P-C", "signal": _healthy()}]},
            ],
        }

    def test_glitched_probe_and_whole_workstation_isolated_others_active(self):
        payload = self._fleet_payload()
        # Put the glitch only on the WS-BETA probe via probe_telemetry shape.
        payload["probe_telemetry"]["probes"][1]["signal"][7] = 1.25
        report = evaluate_probe_fleet(payload)
        self.assertEqual(report.status_code, "PROBE_GLITCH_ISOLATION")
        self.assertEqual(report.glitched_probe_ids, ("P-B",))
        self.assertEqual(report.isolated_probe_ids, ("P-B",))
        self.assertEqual(report.isolated_workstation_ids, ("WS-BETA",))
        self.assertEqual(set(report.active_workstation_ids), {"WS-ALPHA", "WS-GAMMA"})
        isolation = next(w for w in report.workstation_isolations if w.workstation_id == "WS-BETA")
        self.assertEqual(isolation.status_code, "WORKSTATION_ISOLATED")
        self.assertEqual(isolation.glitched_probe_ids, ("P-B",))
        self.assertIn(7, isolation.glitch_indices)
        # Other stations' isolation records stay active.
        for sid in ("WS-ALPHA", "WS-GAMMA"):
            rec = next(w for w in report.workstation_isolations if w.workstation_id == sid)
            self.assertEqual(rec.status_code, "WORKSTATION_ACTIVE")

    def test_all_healthy_fleet_ok(self):
        report = evaluate_probe_fleet([
            {"probe_id": "P1", "workstation_id": "W1", "signal": _healthy()},
            {"probe_id": "P2", "workstation_id": "W2", "signal": _healthy()},
        ])
        self.assertEqual(report.status_code, "OK")
        self.assertEqual(report.hits, ())
        self.assertEqual(report.isolated_workstation_ids, ())
        self.assertEqual(set(report.active_workstation_ids), {"W1", "W2"})

    def test_no_probe_telemetry_status(self):
        report = evaluate_probe_fleet({"workstations": [{"workstation_id": "W1"}]})
        self.assertEqual(report.status_code, "NO_PROBE_TELEMETRY")
        self.assertEqual(report.probes_total, 0)

    def test_extract_signals_supports_flat_and_nested_shapes(self):
        payload = {
            "probes": [{"probe_id": "Q1", "station_id": "S1", "values": [1.0, 2.0, 3.0]}],
            "workstations": [
                {"station_id": "S2", "name": "二号", "signal": [0.1, 0.2, 0.3]},
                {"station_id": "S3", "probes": [{"id": "Q3", "series": [0.4, 0.5, 0.6]}]},
            ],
        }
        signals = extract_probe_signals(payload)
        keys = {(s.probe_id, s.workstation_id) for s in signals}
        self.assertIn(("Q1", "S1"), keys)
        self.assertIn(("S2-MAIN", "S2"), keys)
        self.assertIn(("Q3", "S3"), keys)


if __name__ == "__main__":
    unittest.main()
