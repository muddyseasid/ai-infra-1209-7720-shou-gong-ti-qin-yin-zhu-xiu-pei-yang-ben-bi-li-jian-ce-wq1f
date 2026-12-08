"""Orthogonal traffic bucketing, mutex priority arbitration, and cache-guarded routing."""

from violin_luthier_ab.soundpost_ortho_matrix.contracts import (
    LayerBucketDecision,
    MutexCollisionRecord,
    OrthoMatrixOutcome,
)
from violin_luthier_ab.soundpost_ortho_matrix.service import (
    assign_orthogonal_layers,
    resolve_domain_mutex_winners,
    select_arm_by_salt,
    sha256_bucket_index,
)

__all__ = [
    "LayerBucketDecision",
    "MutexCollisionRecord",
    "OrthoMatrixOutcome",
    "assign_orthogonal_layers",
    "resolve_domain_mutex_winners",
    "select_arm_by_salt",
    "sha256_bucket_index",
]
