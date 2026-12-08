"""Contracts for luthier affinity calibration and OOD repair ticket probing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class OosProbeVerdict:
    """Out-of-distribution and calibrated luthier specialty verdict for one ticket."""

    ticket_id: str
    instrument_type: str
    best_specialty: str
    calibrated_confidence: float
    free_energy: float
    min_centroid_dist_sq: float
    is_ood: bool
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "instrument_type": self.instrument_type,
            "best_specialty": self.best_specialty,
            "calibrated_confidence": round(self.calibrated_confidence, 6),
            "free_energy": round(self.free_energy, 6),
            "min_centroid_dist_sq": round(self.min_centroid_dist_sq, 6),
            "is_ood": self.is_ood,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class OosBatchScreening:
    """Result of screening a repair ticket batch into in-distribution vs OOD tickets."""

    in_distribution_ids: tuple[str, ...]
    ood_rejected: tuple[OosProbeVerdict, ...] = field(default_factory=tuple)
    verdicts: tuple[OosProbeVerdict, ...] = field(default_factory=tuple)
    status_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status_code": self.status_code,
            "in_distribution_ids": list(self.in_distribution_ids),
            "ood_rejected": [v.to_dict() for v in self.ood_rejected],
            "verdicts": [v.to_dict() for v in self.verdicts],
        }


@dataclass(frozen=True)
class TemperatureCalibrationReport:
    """Calibration report measuring ECE and NLL before vs after temperature scaling."""

    optimal_temperature: float
    raw_ece: float
    calibrated_ece: float
    raw_nll: float
    calibrated_nll: float
