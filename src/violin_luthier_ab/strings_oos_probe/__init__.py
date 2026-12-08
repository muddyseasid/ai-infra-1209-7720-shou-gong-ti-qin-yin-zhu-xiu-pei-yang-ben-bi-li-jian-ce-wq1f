"""Shifted Softmax affinity scoring, temperature calibration, and OOD ticket gating."""

from violin_luthier_ab.strings_oos_probe.contracts import (
    OosBatchScreening,
    OosProbeVerdict,
    TemperatureCalibrationReport,
)
from violin_luthier_ab.strings_oos_probe.service import (
    evaluate_binary_ece,
    fit_temperature_scaling,
    probe_ticket_ood,
    screen_ticket_batch,
    stable_logsumexp,
    stable_softmax,
)

__all__ = [
    "OosBatchScreening",
    "OosProbeVerdict",
    "TemperatureCalibrationReport",
    "evaluate_binary_ece",
    "fit_temperature_scaling",
    "probe_ticket_ood",
    "screen_ticket_batch",
    "stable_logsumexp",
    "stable_softmax",
]
