"""Numerically stable Softmax/LogSumExp, temperature calibration, and OOD ticket gating."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from violin_luthier_ab.luthier_req_router.contracts import (
    ACOUSTIC_FEATURES,
    SUPPORTED_INSTRUMENTS,
    AcousticTicket,
)
from violin_luthier_ab.strings_oos_probe.contracts import (
    OosBatchScreening,
    OosProbeVerdict,
    TemperatureCalibrationReport,
)


def stable_logsumexp(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute log(sum(exp(z / T))) using max-shift stabilization for extreme logits."""
    if not logits:
        raise ValueError("stable_logsumexp requires non-empty logits")
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [float(z) / temperature for z in logits]
    m = max(scaled)
    if not math.isfinite(m):
        raise ValueError("non-finite logit in stable_logsumexp")
    acc = sum(math.exp(x - m) for x in scaled)
    return m + math.log(acc)


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute temperature-scaled Softmax probabilities without overflow or 0/0 NaN."""
    if not logits:
        return []
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [float(z) / temperature for z in logits]
    m = max(scaled)
    exps = [math.exp(x - m) for x in scaled]
    denom = sum(exps)
    return [val / denom for val in exps]


def evaluate_binary_ece(probs: Sequence[float], labels: Sequence[int], n_bins: int = 10) -> float:
    """Compute Expected Calibration Error across equal-width confidence buckets."""
    if len(probs) != len(labels):
        raise ValueError("probs and labels lengths must match")
    if not probs:
        return 0.0
    n = len(probs)
    ece = 0.0
    for b in range(n_bins):
        lo = b / n_bins
        hi = (b + 1) / n_bins
        bucket = [i for i, p in enumerate(probs) if (lo <= p <= hi if b == n_bins - 1 else lo <= p < hi)]
        if not bucket:
            continue
        conf = sum(probs[i] for i in bucket) / len(bucket)
        acc = sum(float(labels[i]) for i in bucket) / len(bucket)
        ece += (len(bucket) / n) * abs(acc - conf)
    return ece


def _mean_binary_nll(logits: Sequence[float], labels: Sequence[int], temp: float) -> float:
    total = 0.0
    for z, y in zip(logits, labels):
        s = float(z) / temp
        if s >= 0.0:
            total += s + math.log1p(math.exp(-s)) - y * s
        else:
            total += math.log1p(math.exp(s)) - y * s
    return total / max(1, len(logits))


def fit_temperature_scaling(
    logits: Sequence[float],
    labels: Sequence[int],
    low_temp: float = 0.3,
    high_temp: float = 7.5,
    grid_steps: int = 120,
) -> TemperatureCalibrationReport:
    """Optimize scalar temperature to minimize NLL and report ECE improvement."""
    if not logits or len(logits) != len(labels):
        raise ValueError("aligned non-empty logits and labels required")
    raw_probs = [1.0 / (1.0 + math.exp(-max(-500.0, min(500.0, z)))) for z in logits]
    raw_ece = evaluate_binary_ece(raw_probs, labels)
    raw_nll = _mean_binary_nll(logits, labels, 1.0)

    best_t = 1.0
    best_nll = raw_nll
    for step in range(grid_steps + 1):
        cand_t = low_temp + (high_temp - low_temp) * (step / grid_steps)
        cand_nll = _mean_binary_nll(logits, labels, cand_t)
        if cand_nll < best_nll:
            best_nll = cand_nll
            best_t = cand_t

    cal_probs = [1.0 / (1.0 + math.exp(-max(-500.0, min(500.0, z / best_t)))) for z in logits]
    cal_ece = evaluate_binary_ece(cal_probs, labels)
    return TemperatureCalibrationReport(
        optimal_temperature=best_t,
        raw_ece=raw_ece,
        calibrated_ece=cal_ece,
        raw_nll=raw_nll,
        calibrated_nll=best_nll,
    )


def _standardize_ticket_vector(
    ticket: AcousticTicket,
    norm_ref: Mapping[str, Mapping[str, float]],
    eps: float = 1e-8,
) -> tuple[float, ...]:
    z_vec: list[float] = []
    for name, raw_val in zip(ACOUSTIC_FEATURES, ticket.acoustic_vector):
        ref = norm_ref.get(name, {})
        mean_v = float(ref.get("mean", 0.0))
        std_v = float(ref.get("std", 1.0))
        z_vec.append((raw_val - mean_v) / math.sqrt(std_v * std_v + eps))
    return tuple(z_vec)


def probe_ticket_ood(
    ticket: AcousticTicket,
    seed_cfg: Mapping[str, Any],
) -> OosProbeVerdict:
    """Score luthier specialty affinity logits and reject out-of-distribution repair tickets."""
    norm_ref = seed_cfg.get("acoustic_norm_ref") or {}
    centroids: dict[str, Sequence[float]] = seed_cfg.get("luthier_centroids") or {
        "master_baroque": [0.2, 0.3, -0.1, 0.1],
        "symphonic_spruce": [0.6, -0.2, 0.4, 0.2],
        "wolf_tone_surgeon": [-0.3, 0.5, 0.2, -0.4],
    }
    temperature = float(seed_cfg.get("temperature", 1.3))
    energy_threshold = float(seed_cfg.get("ood_energy_threshold", -1.15))
    max_dist_sq = float(seed_cfg.get("max_acoustic_distance_sq", 16.0))
    eps = float(seed_cfg.get("welford_eps", 1e-8))

    z_vec = _standardize_ticket_vector(ticket, norm_ref, eps=eps)
    ordered_specialties = sorted(centroids.keys())
    logits: list[float] = []
    dists: list[float] = []
    for spec in ordered_specialties:
        c_vec = centroids[spec]
        dist_sq = sum((z - float(c)) ** 2 for z, c in zip(z_vec, c_vec))
        dists.append(dist_sq)
        # Higher affinity logit for closer centroid; severe distance shifts energy upward.
        logit = 1.6 - 0.35 * dist_sq
        if spec == "wolf_tone_surgeon" and ticket.wolf_tone_priority:
            logit += 0.55
        logits.append(logit)

    probs = stable_softmax(logits, temperature=temperature)
    free_energy = -temperature * stable_logsumexp(logits, temperature=temperature)
    min_dist_sq = min(dists)
    best_idx = max(range(len(ordered_specialties)), key=lambda i: (probs[i], ordered_specialties[i]))

    unsupported = ticket.instrument_type not in SUPPORTED_INSTRUMENTS
    is_ood = unsupported or (free_energy > energy_threshold) or (min_dist_sq > max_dist_sq)
    reason = "OOD_TICKET_REJECTED" if is_ood else "IN_DISTRIBUTION"

    return OosProbeVerdict(
        ticket_id=ticket.ticket_id,
        instrument_type=ticket.instrument_type,
        best_specialty=ordered_specialties[best_idx],
        calibrated_confidence=probs[best_idx],
        free_energy=free_energy,
        min_centroid_dist_sq=min_dist_sq,
        is_ood=is_ood,
        reason_code=reason,
    )


def screen_ticket_batch(
    tickets: Sequence[AcousticTicket],
    seed_cfg: Mapping[str, Any],
) -> tuple[tuple[AcousticTicket, ...], OosBatchScreening]:
    """Partition valid tickets into in-distribution tickets and OOD rejections."""
    if not tickets:
        return (), OosBatchScreening(in_distribution_ids=(), status_code="EMPTY_TICKET_BATCH")

    in_dist: list[AcousticTicket] = []
    verdicts: list[OosProbeVerdict] = []
    rejected: list[OosProbeVerdict] = []
    for ticket in tickets:
        verdict = probe_ticket_ood(ticket, seed_cfg)
        verdicts.append(verdict)
        if verdict.is_ood:
            rejected.append(verdict)
        else:
            in_dist.append(ticket)

    status = "OK" if in_dist else "ALL_TICKETS_OOD"
    screening = OosBatchScreening(
        in_distribution_ids=tuple(t.ticket_id for t in in_dist),
        ood_rejected=tuple(rejected),
        verdicts=tuple(verdicts),
        status_code=status,
    )
    return tuple(in_dist), screening
