"""Scale-invariant quantile calibration, Reciprocal Rank Fusion (RRF), and stable LogSumExp."""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from ..floral_query_matcher.contracts import ChannelHit
from .contracts import (
    CalibratedCandidate,
    FusionHyperParams,
    FusionOutcome,
    LogitStabilityReport,
)


def stable_logsumexp(logits: Sequence[float], temperature: float = 1.0) -> float:
    """ guard: max-shifted LogSumExp avoiding exp() overflow/underflow for extreme logits."""
    if not logits:
        raise ValueError("stable_logsumexp requires at least one finite logit")
    if temperature <= 0.0 or not math.isfinite(temperature):
        raise ValueError(f"temperature must be positive and finite, got {temperature}")
    scaled: list[float] = []
    for val in logits:
        fval = float(val)
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite logit encountered: {val}")
        scaled.append(fval / temperature)

    peak = max(scaled)
    acc = 0.0
    for item in scaled:
        diff = item - peak
        acc += math.exp(diff) if diff > -745.0 else 0.0
    if acc <= 0.0:
        return peak
    return peak + math.log(acc)


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> tuple[float, ...]:
    """ guard: numerically stable Softmax derived via max-shifted LogSumExp."""
    if not logits:
        return ()
    lse = stable_logsumexp(logits, temperature=temperature)
    probs: list[float] = []
    for val in logits:
        exponent = (float(val) / temperature) - lse
        probs.append(math.exp(exponent) if exponent > -745.0 else 0.0)
    total = sum(probs)
    if total <= 0.0 or not math.isfinite(total):
        uniform = 1.0 / len(logits)
        return tuple(uniform for _ in logits)
    return tuple(p / total for p in probs)


def build_logit_stability_report(
    logits: Sequence[float],
    temperature: float = 1.0,
) -> LogitStabilityReport:
    if not logits:
        return LogitStabilityReport(
            input_count=0,
            temperature=temperature,
            max_logit=0.0,
            min_logit=0.0,
            logsumexp_value=0.0,
            probabilities=(),
            prob_sum=0.0,
            all_finite=True,
        )
    lse = stable_logsumexp(logits, temperature=temperature)
    probs = stable_softmax(logits, temperature=temperature)
    prob_sum = sum(probs)
    all_finite = math.isfinite(lse) and math.isfinite(prob_sum) and all(
        math.isfinite(p) for p in probs
    )
    return LogitStabilityReport(
        input_count=len(logits),
        temperature=temperature,
        max_logit=max(float(x) for x in logits),
        min_logit=min(float(x) for x in logits),
        logsumexp_value=lse,
        probabilities=probs,
        prob_sum=prob_sum,
        all_finite=all_finite,
    )


def compute_rank_and_quantile_map(
    hits: Sequence[ChannelHit],
) -> tuple[dict[str, int], dict[str, float], dict[str, float]]:
    """ guard: strictly rank-based empirical quantile calibration invariant to scale factor c > 0."""
    if not hits:
        return {}, {}, {}

    # Sort deterministically by raw score descending, lot_id ascending.
    ordered = sorted(hits, key=lambda h: (-float(h.raw_score), h.lot_id))
    total = len(ordered)
    ranks: dict[str, int] = {}
    quantiles: dict[str, float] = {}
    raw_scores: dict[str, float] = {}

    # Assign mid-rank quantiles for tied scores so constant scaling preserves identical quantiles.
    idx = 0
    while idx < total:
        end = idx + 1
        base_score = float(ordered[idx].raw_score)
        while end < total and math.isclose(
            float(ordered[end].raw_score),
            base_score,
            rel_tol=1e-12,
            abs_tol=1e-12,
        ):
            end += 1
        avg_zero_based_rank = 0.5 * (idx + (end - 1))
        if total == 1:
            q_val = 1.0
        else:
            q_val = 1.0 - (avg_zero_based_rank / float(total - 1))
        for pos in range(idx, end):
            hit = ordered[pos]
            ranks[hit.lot_id] = pos + 1
            quantiles[hit.lot_id] = max(0.0, min(1.0, q_val))
            raw_scores[hit.lot_id] = float(hit.raw_score)
        idx = end

    return ranks, quantiles, raw_scores


def fuse_channels_calibrated(
    query_id: str,
    channel_hits: Mapping[str, Sequence[ChannelHit]],
    params: FusionHyperParams,
) -> FusionOutcome:
    """Combine heterogeneous channels via weighted RRF + empirical quantile calibration + LogSumExp."""
    active_channels = sorted(channel_hits.keys())
    per_channel_ranks: dict[str, dict[str, int]] = {}
    per_channel_quantiles: dict[str, dict[str, float]] = {}
    per_channel_raws: dict[str, dict[str, float]] = {}
    coverage: dict[str, int] = {}
    all_lot_ids: set[str] = set()

    for ch_name in active_channels:
        hits = channel_hits[ch_name]
        ranks, quantiles, raws = compute_rank_and_quantile_map(hits)
        per_channel_ranks[ch_name] = ranks
        per_channel_quantiles[ch_name] = quantiles
        per_channel_raws[ch_name] = raws
        coverage[ch_name] = len(ranks)
        all_lot_ids.update(ranks.keys())

    if not all_lot_ids:
        return FusionOutcome(
            query_id=query_id,
            params=params,
            candidates=(),
            logsumexp_partition=0.0,
            channel_coverage=coverage,
        )

    total_weight = sum(
        max(0.0, float(params.channel_weights.get(ch, 1.0))) for ch in active_channels
    )
    if total_weight <= 0.0:
        total_weight = float(len(active_channels))

    scored_rows: list[
        tuple[float, float, float, str, dict[str, int], dict[str, float], dict[str, float]]
    ] = []

    for lot_id in sorted(all_lot_ids):
        rrf_sum = 0.0
        q_sum = 0.0
        lot_ranks: dict[str, int] = {}
        lot_quantiles: dict[str, float] = {}
        lot_raws: dict[str, float] = {}

        for ch_name in active_channels:
            weight = max(0.0, float(params.channel_weights.get(ch_name, 1.0))) / total_weight
            if lot_id in per_channel_ranks[ch_name]:
                ch_rank = per_channel_ranks[ch_name][lot_id]
                ch_q = per_channel_quantiles[ch_name][lot_id]
                lot_ranks[ch_name] = ch_rank
                lot_quantiles[ch_name] = ch_q
                lot_raws[ch_name] = per_channel_raws[ch_name][lot_id]
                rrf_sum += weight * (1.0 / (params.rrf_k + float(ch_rank)))
                q_sum += weight * ch_q

        # Normalize RRF into comparable [0, 1] range using theoretical rank-1 ceiling 1 / (rrf_k + 1).
        rrf_ceiling = 1.0 / (params.rrf_k + 1.0)
        normalized_rrf = rrf_sum / rrf_ceiling if rrf_ceiling > 0.0 else 0.0
        blended = (params.rrf_blend * normalized_rrf) + (params.quantile_blend * q_sum)
        scored_rows.append(
            (blended, rrf_sum, q_sum, lot_id, lot_ranks, lot_quantiles, lot_raws)
        )

    scored_rows.sort(key=lambda row: (-row[0], -row[1], row[3]))

    # Compute numerically stable posterior probabilities over candidate fused logits.
    fused_logits = [row[0] * 10.0 for row in scored_rows]
    lse_partition = stable_logsumexp(fused_logits, temperature=params.logit_temperature)
    posteriors = stable_softmax(fused_logits, temperature=params.logit_temperature)

    candidates = tuple(
        CalibratedCandidate(
            lot_id=row[3],
            fused_rank=idx,
            rrf_score=row[1],
            quantile_score=row[2],
            blended_score=row[0],
            posterior_prob=posteriors[idx - 1],
            channel_ranks=row[4],
            channel_quantiles=row[5],
            channel_raw_scores=row[6],
        )
        for idx, row in enumerate(scored_rows, start=1)
    )
    return FusionOutcome(
        query_id=query_id,
        params=params,
        candidates=candidates,
        logsumexp_partition=lse_partition,
        channel_coverage=coverage,
    )
