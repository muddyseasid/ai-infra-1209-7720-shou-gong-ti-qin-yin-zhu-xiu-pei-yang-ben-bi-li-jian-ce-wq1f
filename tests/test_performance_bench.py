"""Tests for the performance benchmark gates and report readback."""

import json
import tempfile
import unittest
from pathlib import Path

from violin_luthier_ab.performance_bench import run_benchmark


class TestPerformanceBench(unittest.TestCase):
    def test_default_gates_pass_with_margins(self):
        report = run_benchmark()
        data = report.to_dict()
        self.assertTrue(report.passed, msg=json.dumps(data["checks"], ensure_ascii=False, indent=2))
        # 高峰吞吐须高出基线三成.
        self.assertGreaterEqual(data["throughput_ratio"], 1.30)
        self.assertGreater(data["peak_throughput_ops_per_sec"], 0.0)
        self.assertGreater(data["baseline_throughput_ops_per_sec"], 0.0)
        # 尾时延与峰值内存守住上限 (defaults: 100 ms p99, 256 MiB RSS).
        self.assertLessEqual(data["tail_latency_p99_ms"], data["max_tail_latency_p99_ms"])
        self.assertLessEqual(data["peak_rss_mb"], data["max_peak_memory_mb"])
        self.assertIn("throughput_vs_baseline", data["checks"])
        self.assertIn("tail_latency_p99", data["checks"])
        self.assertIn("peak_memory", data["checks"])
        # Latency summary is coherent.
        self.assertLessEqual(data["peak_latency"]["p50_ms"], data["peak_latency"]["p99_ms"])
        self.assertLessEqual(data["peak_latency"]["p99_ms"], data["peak_latency"]["max_ms"] + 1e-9)

    def test_report_written_as_readable_json(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "bench_report.json"
            report = run_benchmark(
                peak_iterations=120,
                baseline_iterations=20,
                warmup=5,
                output_path=out,
            )
            self.assertTrue(out.exists())
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["passed"], report.passed)
            self.assertIn("throughput_ratio", data)

    def test_strict_thresholds_can_fail(self):
        # An impossibly tight latency cap must be reported as a failed gate.
        report = run_benchmark(
            peak_iterations=60,
            baseline_iterations=10,
            warmup=2,
            max_tail_latency_p99_ms=0.000001,
        )
        self.assertFalse(report.passed)
        self.assertFalse(report.checks["tail_latency_p99"]["pass"])


if __name__ == "__main__":
    unittest.main()
