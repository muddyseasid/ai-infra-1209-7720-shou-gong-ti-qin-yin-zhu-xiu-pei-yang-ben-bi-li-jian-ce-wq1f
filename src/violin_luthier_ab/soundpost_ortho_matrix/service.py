"""Deterministic salted hashing, priority mutex arbitration, and cache invalidation."""

from __future__ import annotations

import hashlib
from typing import Sequence

from violin_luthier_ab.luthier_req_router.contracts import AcousticTicket
from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.soundpost_ortho_matrix.contracts import (
    LayerBucketDecision,
    MutexCollisionRecord,
    OrthoMatrixOutcome,
)
from violin_luthier_ab.violin_exp_registry.contracts import (
    ArmWeightSpec,
    ExperimentEdition,
    ExperimentLayerSpec,
)
from violin_luthier_ab.violin_exp_registry.service import assert_registry_hash_current

BUCKET_MODULO = 10_000


def sha256_bucket_index(layer_salt: str, entity_key: str, modulo: int = BUCKET_MODULO) -> int:
    """Compute deterministic integer bucket in [0, modulo) using SHA-256."""
    digest = hashlib.sha256(f"{layer_salt}:{entity_key}".encode("utf-8")).hexdigest()
    return int(digest[:12], 16) % modulo


def select_arm_by_salt(
    layer_salt: str,
    entity_key: str,
    arms: Sequence[ArmWeightSpec],
) -> tuple[str, int]:
    """Map an entity key deterministically to an arm weighted proportionally across 10,000 slots."""
    if not arms:
        raise ValueError("arms cannot be empty")
    total_w = sum(max(0.0, a.weight) for a in arms)
    if total_w <= 0.0:
        raise ValueError("sum of arm weights must be strictly positive")

    slot = sha256_bucket_index(layer_salt, entity_key, BUCKET_MODULO)
    sorted_arms = sorted(arms, key=lambda a: a.arm_id)
    cumulative = 0.0
    for idx, arm in enumerate(sorted_arms):
        if idx == len(sorted_arms) - 1:
            return arm.arm_id, slot
        cumulative += (max(0.0, arm.weight) / total_w) * BUCKET_MODULO
        if slot < cumulative:
            return arm.arm_id, slot
    return sorted_arms[-1].arm_id, slot


def resolve_domain_mutex_winners(
    layers: Sequence[ExperimentLayerSpec],
    dispatch_epoch: int,
) -> tuple[tuple[ExperimentLayerSpec, ...], tuple[MutexCollisionRecord, ...]]:
    """Arbitrate contending active layers per mutex_domain independent of input order.

    Layers are eligible when active=True and dispatch_epoch falls in [effective_start, effective_end).
    Winner per mutex_domain is selected deterministically by (-priority, layer_id).
    """
    eligible = [
        lyr
        for lyr in layers
        if lyr.active and (lyr.effective_start <= dispatch_epoch < lyr.effective_end)
    ]
    by_domain: dict[str, list[ExperimentLayerSpec]] = {}
    for lyr in eligible:
        by_domain.setdefault(lyr.mutex_domain, []).append(lyr)

    winners: list[ExperimentLayerSpec] = []
    collisions: list[MutexCollisionRecord] = []
    for domain in sorted(by_domain):
        contenders = sorted(by_domain[domain], key=lambda x: (-x.priority, x.layer_id))
        winner = contenders[0]
        winners.append(winner)
        if len(contenders) > 1:
            collisions.append(
                MutexCollisionRecord(
                    mutex_domain=domain,
                    winning_layer=winner.layer_id,
                    winning_priority=winner.priority,
                    suppressed_layers=tuple(c.layer_id for c in contenders[1:]),
                )
            )
    winners.sort(key=lambda x: (x.mutex_domain, x.layer_id))
    return tuple(winners), tuple(collisions)


def assign_orthogonal_layers(
    batch_id: str,
    tickets: Sequence[AcousticTicket],
    dispatch_epoch: int,
    edition: ExperimentEdition,
    store: LuthierRegistryStore | None = None,
    use_cache: bool = True,
) -> OrthoMatrixOutcome:
    """Assign validated tickets across winning orthogonal layers under active config_hash."""
    if store is not None:
        assert_registry_hash_current(store, edition.config_hash, edition.registry_id)

    if not tickets:
        return OrthoMatrixOutcome(
            batch_id=batch_id,
            config_hash=edition.config_hash,
            revision=edition.revision,
            decisions=(),
            overlap_markers=tuple(c.to_dict() for c in edition.overlap_conflicts),
            cache_hit=False,
            status_code="EMPTY_TICKET_BATCH",
        )

    cache_key = f"route:{batch_id}:{dispatch_epoch}:{','.join(t.ticket_id for t in tickets)}"
    if store is not None and use_cache:
        cached = store.load_route_cache(cache_key, expected_hash=edition.config_hash)
        if cached is not None:
            rehydrated = tuple(
                LayerBucketDecision(
                    ticket_id=d["ticket_id"],
                    layer_id=d["layer_id"],
                    mutex_domain=d["mutex_domain"],
                    assigned_arm=d["assigned_arm"],
                    bucket_slot=int(d["bucket_slot"]),
                    tripped_fallback=bool(d["tripped_fallback"]),
                    reason_code=d["reason_code"],
                )
                for d in cached["decisions"]
            )
            collisions = tuple(
                MutexCollisionRecord(
                    mutex_domain=c["mutex_domain"],
                    winning_layer=c["winning_layer"],
                    winning_priority=int(c["winning_priority"]),
                    suppressed_layers=tuple(c["suppressed_layers"]),
                    marker_code=c.get("marker_code", "MUTEX_ARBITRATED"),
                )
                for c in cached["mutex_collisions"]
            )
            return OrthoMatrixOutcome(
                batch_id=batch_id,
                config_hash=edition.config_hash,
                revision=edition.revision,
                decisions=rehydrated,
                mutex_collisions=collisions,
                overlap_markers=tuple(cached["overlap_markers"]),
                cache_hit=True,
                status_code=cached["status_code"],
            )

    winners, collisions = resolve_domain_mutex_winners(edition.layers, dispatch_epoch)
    decisions: list[LayerBucketDecision] = []
    for ticket in tickets:
        for layer in winners:
            if layer.tripped:
                decisions.append(
                    LayerBucketDecision(
                        ticket_id=ticket.ticket_id,
                        layer_id=layer.layer_id,
                        mutex_domain=layer.mutex_domain,
                        assigned_arm=layer.fallback_arm,
                        bucket_slot=-1,
                        tripped_fallback=True,
                        reason_code="BREAKER_FALLBACK_ACTIVE",
                    )
                )
            else:
                arm_id, slot = select_arm_by_salt(layer.layer_salt, ticket.salt_entity_key, layer.arms)
                decisions.append(
                    LayerBucketDecision(
                        ticket_id=ticket.ticket_id,
                        layer_id=layer.layer_id,
                        mutex_domain=layer.mutex_domain,
                        assigned_arm=arm_id,
                        bucket_slot=slot,
                        tripped_fallback=False,
                        reason_code="ASSIGNED_ORTHOGONAL",
                    )
                )

    status = "OK" if winners else "NO_ELIGIBLE_LAYERS"
    outcome = OrthoMatrixOutcome(
        batch_id=batch_id,
        config_hash=edition.config_hash,
        revision=edition.revision,
        decisions=tuple(decisions),
        mutex_collisions=collisions,
        overlap_markers=tuple(c.to_dict() for c in edition.overlap_conflicts),
        cache_hit=False,
        status_code=status,
    )
    if store is not None:
        store.save_route_cache(cache_key, edition.config_hash, outcome.to_dict())
    return outcome
