"""Contracts for the peak-throughput / tail-latency / peak-memory benchmark."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BenchThresholds:
    """Performance gates from the monitoring SLO."""

    min_throughput_ratio: float = 1.30
    max_tail_latency_p99_ms: float = 100.0
    max_peak_memory_mb: float = 256.0
    baseline_reference_ops_per_sec: float = 0.0
    peak_iterations: int = 1000
    baseline_iterations: int = 300
    warmup: int = 30
    rounds: int = 4

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_throughput_ratio": self.min_throughput_ratio,
            "max_tail_latency_p99_ms": self.max_tail_latency_p99_ms,
            "max_peak_memory_mb": self.max_peak_memory_mb,
            "baseline_reference_ops_per_sec": self.baseline_reference_ops_per_sec,
            "peak_iterations": self.peak_iterations,
            "baseline_iterations": self.baseline_iterations,
            "warmup": self.warmup,
            "rounds": self.rounds,
        }


@dataclass(frozen=True)
class LatencySummary:
    count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    mean_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "mean_ms": round(self.mean_ms, 6),
            "p50_ms": round(self.p50_ms, 6),
            "p95_ms": round(self.p95_ms, 6),
            "p99_ms": round(self.p99_ms, 6),
            "max_ms": round(self.max_ms, 6),
        }


@dataclass(frozen=True)
class BenchmarkReport:
    """Full benchmark measurement with explicit pass/fail checks."""

    passed: bool
    workload: str
    thresholds: BenchThresholds
    peak_throughput_ops_per_sec: float
    baseline_throughput_ops_per_sec: float
    throughput_ratio: float
    peak_latency: LatencySummary
    baseline_latency: LatencySummary
    peak_rss_mb: float
    tracemalloc_peak_mb: float
    duration_s: float
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    reference_throughput_ratio: float | None = None
    measurements: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.passed

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.passed,
            "passed": self.passed,
            "workload": self.workload,
            "unit": self.measurements.get("unit", "one monitoring record"),
            "thresholds": self.thresholds.to_dict(),
            "peak_throughput_ops_per_sec": round(self.peak_throughput_ops_per_sec, 2),
            "baseline_throughput_ops_per_sec": round(self.baseline_throughput_ops_per_sec, 2),
            "throughput_ratio": round(self.throughput_ratio, 4),
            "min_throughput_ratio": self.thresholds.min_throughput_ratio,
            "reference_baseline_ops_per_sec": self.thresholds.baseline_reference_ops_per_sec,
            "reference_throughput_ratio": (
                None if self.reference_throughput_ratio is None else round(self.reference_throughput_ratio, 4)
            ),
            "peak_latency": self.peak_latency.to_dict(),
            "baseline_latency": self.baseline_latency.to_dict(),
            "tail_latency_p99_ms": self.peak_latency.p99_ms,
            "p99_latency_ms": self.peak_latency.p99_ms,
            "max_latency_ms": self.peak_latency.max_ms,
            "max_tail_latency_p99_ms": self.thresholds.max_tail_latency_p99_ms,
            "peak_memory_mb": round(self.peak_rss_mb, 3),
            "peak_rss_mb": round(self.peak_rss_mb, 3),
            "tracemalloc_peak_mb": round(self.tracemalloc_peak_mb, 3),
            "max_peak_memory_mb": self.thresholds.max_peak_memory_mb,
            "duration_s": round(self.duration_s, 4),
            "checks": self.checks,
            "measurements": self.measurements,
        }
