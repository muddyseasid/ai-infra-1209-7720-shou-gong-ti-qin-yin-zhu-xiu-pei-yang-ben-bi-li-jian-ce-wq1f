"""Orchestration pipeline across all 8 violin luthier A/B routing and safety subpackages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from violin_luthier_ab.buzz_rework_breaker import evaluate_and_apply_breaker
from violin_luthier_ab.luthier_ab_ledger import (
    build_ledger_overview,
    export_ab_ledger_bundle,
    record_dispatch_outcome,
)
from violin_luthier_ab.luthier_req_router import prepare_repair_tickets
from violin_luthier_ab.luthier_store import LuthierRegistryStore
from violin_luthier_ab.soundpost_ortho_matrix import assign_orthogonal_layers
from violin_luthier_ab.strings_oos_probe import screen_ticket_batch
from violin_luthier_ab.strings_uplift_eval import ArmOutcomeSeries, compute_welch_uplift
from violin_luthier_ab.tone_srm_monitor import analyze_tone_telemetry
from violin_luthier_ab.violin_exp_registry import (
    ensure_initial_edition,
    get_current_edition,
    publish_experiment_edition,
)


def read_json_config(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


class LuthierExperimentPipeline:
    """Coordinated A/B routing, SRM/Welford monitoring, and circuit-break pipeline."""

    def __init__(
        self,
        store: LuthierRegistryStore,
        policy_spec: dict[str, Any],
        seed_cfg: dict[str, Any],
    ) -> None:
        self.store = store
        self.policy_spec = dict(policy_spec)
        self.seed_cfg = dict(seed_cfg)
        self.registry_id = str(self.policy_spec.get("registry_id", "workshop-soundpost-ab"))
        ensure_initial_edition(self.store, self.policy_spec)

    def current_registry(self) -> dict[str, Any]:
        return get_current_edition(self.store, self.registry_id).to_dict()

    def publish_registry(self, spec: dict[str, Any]) -> dict[str, Any]:
        return publish_experiment_edition(self.store, spec).to_dict()

    def run_dispatch_cycle(
        self,
        batch_payload: dict[str, Any],
        persist: bool = True,
        apply_breaker: bool = True,
    ) -> dict[str, Any]:
        edition = get_current_edition(self.store, self.registry_id)
        parsed = prepare_repair_tickets(batch_payload)
        in_dist_tickets, oos_report = screen_ticket_batch(parsed.valid_tickets, self.seed_cfg)

        ortho = assign_orthogonal_layers(
            batch_id=parsed.dispatch_batch_id,
            tickets=in_dist_tickets,
            dispatch_epoch=parsed.dispatch_epoch,
            edition=edition,
            store=self.store,
        )

        rejected_records = [inv.to_dict() for inv in parsed.invalid_tickets] + [
            ood.to_dict() for ood in oos_report.ood_rejected
        ]
        ledger_receipt = None
        if persist:
            ledger_receipt = record_dispatch_outcome(
                store=self.store,
                outcome=ortho,
                rejected_tickets=rejected_records,
                registry_id=self.registry_id,
            ).to_dict()

        telemetry_report = None
        breaker_decision = None
        uplift_report = None
        raw_tel = batch_payload.get("arm_telemetry")
        if isinstance(raw_tel, dict):
            telemetry_report, breaker_decision, uplift_report = self._evaluate_telemetry_and_breaker(
                raw_tel=raw_tel,
                apply_breaker=apply_breaker,
            )

        return {
            "edition": edition.to_dict(),
            "routing": parsed.to_dict(),
            "oos_screening": oos_report.to_dict(),
            "ortho_matrix": ortho.to_dict(),
            "ledger_receipt": ledger_receipt,
            "telemetry": None if telemetry_report is None else telemetry_report.to_dict(),
            "breaker": None if breaker_decision is None else breaker_decision.to_dict(),
            "uplift": None if uplift_report is None else uplift_report.to_dict(),
            "active_edition_after": get_current_edition(self.store, self.registry_id).to_dict(),
        }

    def _evaluate_telemetry_and_breaker(
        self,
        raw_tel: dict[str, Any],
        apply_breaker: bool,
    ) -> tuple[Any, Any, Any]:
        edition = get_current_edition(self.store, self.registry_id)
        layer_id = str(raw_tel.get("layer_id", "luthier_matching_algo"))
        layer = next((lyr for lyr in edition.layers if lyr.layer_id == layer_id), edition.layers[0])
        expected_weights = {arm.arm_id: arm.weight for arm in layer.arms}

        ctrl_arm = str(raw_tel.get("control_arm", layer.fallback_arm))
        treat_arm = str(raw_tel.get("treatment_arm", layer.arms[-1].arm_id))
        ctrl_series = tuple(float(v) for v in (raw_tel.get("control_buzz_rates") or ()))
        treat_series = tuple(float(v) for v in (raw_tel.get("treatment_buzz_rates") or ()))

        tel = analyze_tone_telemetry(
            layer_id=layer.layer_id,
            control_arm=ctrl_arm,
            treatment_arm=treat_arm,
            observed_counts=raw_tel.get("observed_counts") or {},
            expected_weights=expected_weights,
            control_buzz_rates=ctrl_series,
            treatment_buzz_rates=treat_series,
            chi2_critical=edition.breaker_policy.srm_chi2_critical,
            eps=float(self.seed_cfg.get("welford_eps", 1e-8)),
            raw_treatment_rework_rate=raw_tel.get("raw_treatment_rework_rate"),
        )
        breaker = evaluate_and_apply_breaker(
            telemetry=tel,
            edition=edition,
            store=self.store if apply_breaker else None,
        )
        uplift = compute_welch_uplift(
            control=ArmOutcomeSeries(ctrl_arm, ctrl_series),
            treatment=ArmOutcomeSeries(treat_arm, treat_series),
        )
        return tel, breaker, uplift

    def evaluate_uplift_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        ctrl = ArmOutcomeSeries(
            arm_id=str(payload.get("control_arm", "control")),
            values=tuple(float(v) for v in (payload.get("control_values") or ())),
        )
        treat = ArmOutcomeSeries(
            arm_id=str(payload.get("treatment_arm", "treatment")),
            values=tuple(float(v) for v in (payload.get("treatment_values") or ())),
        )
        return compute_welch_uplift(ctrl, treat).to_dict()

    def ledger_overview(self) -> dict[str, Any]:
        return build_ledger_overview(self.store).to_dict()

    def dump_ledger(self, destination: str | Path) -> dict[str, Any]:
        return export_ab_ledger_bundle(self.store, destination).to_dict()
