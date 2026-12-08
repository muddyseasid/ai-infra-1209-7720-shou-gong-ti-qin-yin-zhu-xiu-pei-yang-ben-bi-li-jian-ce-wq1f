"""Compatibility alias for the adaptive noise policy package."""

from violin_luthier_ab.adaptive_noise_policy import (
    NoiseSuppressionDecision,
    adjudicate_noise_suppression,
    apply_noise_suppression,
    classify_noise_pattern,
)

__all__ = [
    "NoiseSuppressionDecision",
    "adjudicate_noise_suppression",
    "apply_noise_suppression",
    "classify_noise_pattern",
]
