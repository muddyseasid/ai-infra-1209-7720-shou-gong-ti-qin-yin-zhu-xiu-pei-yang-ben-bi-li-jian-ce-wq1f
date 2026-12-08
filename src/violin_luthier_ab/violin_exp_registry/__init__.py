"""Versioned violin experiment registry with optimistic locking and window overlap detection."""

from violin_luthier_ab.violin_exp_registry.contracts import (
    PROPAGATION_TARGETS,
    ArmWeightSpec,
    BreakerPolicySpec,
    ExperimentEdition,
    ExperimentLayerSpec,
    RegistryCommitReceipt,
    WindowOverlapConflict,
)
from violin_luthier_ab.violin_exp_registry.service import (
    assert_registry_hash_current,
    compute_registry_hash,
    detect_overlapping_windows,
    ensure_initial_edition,
    get_current_edition,
    publish_experiment_edition,
    trip_layer_circuit_breaker,
)

__all__ = [
    "PROPAGATION_TARGETS",
    "ArmWeightSpec",
    "BreakerPolicySpec",
    "ExperimentEdition",
    "ExperimentLayerSpec",
    "RegistryCommitReceipt",
    "WindowOverlapConflict",
    "assert_registry_hash_current",
    "compute_registry_hash",
    "detect_overlapping_windows",
    "ensure_initial_edition",
    "get_current_edition",
    "publish_experiment_edition",
    "trip_layer_circuit_breaker",
]
