"""Priority-ordered circuit breaker evaluation and automatic registry rollback."""

from __future__ import annotations

from typing import Sequence

from violin_luthier_ab.buzz_rework_breaker.contracts import (
    DEFAULT_BREAKER_RULES,
    BreakerDecision,
    BreakerRuleHit,
    BreakerRuleSpec,
)
from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.tone_srm_monitor.contracts import ToneTelemetryReport
from violin_luthier_ab.violin_exp_registry.contracts import BreakerPolicySpec, ExperimentEdition
from violin_luthier_ab.violin_exp_registry.service import (
    assert_registry_hash_current,
    trip_layer_circuit_breaker,
)


def _rule_exceeds(
    rule: BreakerRuleSpec,
    telemetry: ToneTelemetryReport,
    policy: BreakerPolicySpec,
) -> BreakerRuleHit | None:
    if rule.metric_name == "treatment_rework_rate":
        if telemetry.treatment_rework_rate > policy.max_buzz_rework_rate:
            return BreakerRuleHit(
                rule_id=rule.rule_id,
                priority=rule.priority,
                observed_value=telemetry.treatment_rework_rate,
                threshold_value=policy.max_buzz_rework_rate,
            )
    elif rule.metric_name == "srm_chi2":
        if telemetry.srm.srm_detected or telemetry.srm.chi2_statistic > policy.srm_chi2_critical:
            return BreakerRuleHit(
                rule_id=rule.rule_id,
                priority=rule.priority,
                observed_value=telemetry.srm.chi2_statistic,
                threshold_value=policy.srm_chi2_critical,
            )
    elif rule.metric_name == "rework_zscore":
        if telemetry.rework_zscore > policy.max_rework_zscore:
            return BreakerRuleHit(
                rule_id=rule.rule_id,
                priority=rule.priority,
                observed_value=telemetry.rework_zscore,
                threshold_value=policy.max_rework_zscore,
            )
    return None


def arbitrate_breaker_rules(
    telemetry: ToneTelemetryReport,
    policy: BreakerPolicySpec,
    rules: Sequence[BreakerRuleSpec] = DEFAULT_BREAKER_RULES,
) -> tuple[BreakerRuleHit | None, tuple[BreakerRuleHit, ...]]:
    """Evaluate all safety rules and return deterministic winner sorted by (-priority, rule_id)."""
    hits: list[BreakerRuleHit] = []
    for rule in rules:
        hit = _rule_exceeds(rule, telemetry, policy)
        if hit is not None:
            hits.append(hit)
    hits.sort(key=lambda h: (-h.priority, h.rule_id))
    winner = hits[0] if hits else None
    return winner, tuple(hits)


def evaluate_and_apply_breaker(
    telemetry: ToneTelemetryReport,
    edition: ExperimentEdition,
    store: LuthierRegistryStore | None = None,
    rules: Sequence[BreakerRuleSpec] = DEFAULT_BREAKER_RULES,
) -> BreakerDecision:
    """Evaluate telemetry against safety thresholds and auto-trip layer in registry if breached."""
    if store is not None:
        assert_registry_hash_current(store, edition.config_hash, edition.registry_id)

    policy = edition.breaker_policy
    if telemetry.status_code == "EMPTY_BUCKET_GUARD":
        return BreakerDecision(
            layer_id=telemetry.layer_id,
            evaluated_config_hash=edition.config_hash,
            tripped=False,
            winning_rule="NONE",
            status_code="EMPTY_BUCKET_GUARD",
        )

    min_samples = policy.min_arm_samples
    if (
        telemetry.control_stats.sample_count < min_samples
        or telemetry.treatment_stats.sample_count < min_samples
    ):
        return BreakerDecision(
            layer_id=telemetry.layer_id,
            evaluated_config_hash=edition.config_hash,
            tripped=False,
            winning_rule="NONE",
            status_code="INSUFFICIENT_SAMPLES_HOLD",
        )

    winner, matched = arbitrate_breaker_rules(telemetry, policy, rules=rules)
    if winner is None:
        return BreakerDecision(
            layer_id=telemetry.layer_id,
            evaluated_config_hash=edition.config_hash,
            tripped=False,
            winning_rule="NONE",
            status_code="BREAKER_CLEAR",
            matched_rules=(),
        )

    new_hash = None
    new_rev = None
    if store is not None:
        receipt = trip_layer_circuit_breaker(
            store=store,
            registry_id=edition.registry_id,
            layer_id=telemetry.layer_id,
            trigger_rule=winner.rule_id,
            rework_rate=telemetry.treatment_rework_rate,
            rework_zscore=telemetry.rework_zscore,
            srm_chi2=telemetry.srm.chi2_statistic,
        )
        new_hash = receipt.edition.config_hash
        new_rev = receipt.edition.revision

    return BreakerDecision(
        layer_id=telemetry.layer_id,
        evaluated_config_hash=edition.config_hash,
        tripped=True,
        winning_rule=winner.rule_id,
        status_code="BREAKER_TRIPPED",
        matched_rules=matched,
        new_config_hash=new_hash,
        new_revision=new_rev,
    )
