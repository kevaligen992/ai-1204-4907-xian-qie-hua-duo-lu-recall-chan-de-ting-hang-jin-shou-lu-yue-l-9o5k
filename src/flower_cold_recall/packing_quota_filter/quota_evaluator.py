"""Cold-chain carton packing quota validation and zero-safe evaluation metrics."""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from .contracts import (
    METRIC_STATUS_EMPTY_GROUND_TRUTH,
    METRIC_STATUS_EMPTY_RECALL_POOL,
    METRIC_STATUS_OK,
    METRIC_STATUS_ZERO_DELIVERABLE,
    DegradedQualityMetrics,
    PackingCandidateSpec,
    PackingFilterOutcome,
    PackingQuotaDecision,
    RouteCargoQuota,
)


def compute_required_cartons(requested_stems: int, stems_per_carton: int) -> int:
    if requested_stems <= 0:
        return 0
    per_box = max(1, int(stems_per_carton))
    return int(math.ceil(float(requested_stems) / float(per_box)))


def evaluate_single_packing_quota(
    spec: PackingCandidateSpec,
    quota_map: Mapping[tuple[str, str], RouteCargoQuota],
    *,
    default_max_cartons: int = 18,
    default_max_weight_kg: float = 240.0,
) -> PackingQuotaDecision:
    """Validate lot stem inventory, refrigerated carton cap, and cold-chain weight budget."""
    req_cartons = compute_required_cartons(spec.requested_stems, spec.stems_per_carton)
    req_weight = req_cartons * max(0.0, float(spec.weight_kg_per_carton))
    route_key = (spec.origin_hub.upper(), spec.dest_hub.upper())
    quota = quota_map.get(route_key)

    base_carton_cap = quota.remaining_cartons if quota is not None else default_max_cartons
    rem_weight = quota.remaining_weight_kg if quota is not None else default_max_weight_kg
    effective_cap = (
        min(base_carton_cap, spec.route_max_cartons_override)
        if spec.route_max_cartons_override is not None
        else base_carton_cap
    )

    if spec.requested_stems <= 0:
        return PackingQuotaDecision(
            lot_id=spec.lot_id,
            origin_hub=spec.origin_hub,
            dest_hub=spec.dest_hub,
            passed=False,
            required_cartons=0,
            required_weight_kg=0.0,
            effective_carton_cap=effective_cap,
            remaining_weight_kg=rem_weight,
            reason_code="INVALID_STEM_REQUEST",
            reason_detail="Requested stem count must be strictly positive",
        )

    if spec.available_stems < spec.requested_stems:
        return PackingQuotaDecision(
            lot_id=spec.lot_id,
            origin_hub=spec.origin_hub,
            dest_hub=spec.dest_hub,
            passed=False,
            required_cartons=req_cartons,
            required_weight_kg=req_weight,
            effective_carton_cap=effective_cap,
            remaining_weight_kg=rem_weight,
            reason_code="QUOTA_STEM_SHORTAGE",
            reason_detail=(
                f"Available stems {spec.available_stems} < requested {spec.requested_stems}"
            ),
        )

    if req_cartons > effective_cap:
        return PackingQuotaDecision(
            lot_id=spec.lot_id,
            origin_hub=spec.origin_hub,
            dest_hub=spec.dest_hub,
            passed=False,
            required_cartons=req_cartons,
            required_weight_kg=req_weight,
            effective_carton_cap=effective_cap,
            remaining_weight_kg=rem_weight,
            reason_code="QUOTA_CARTON_OVERFLOW",
            reason_detail=(
                f"Required cartons {req_cartons} exceeds effective route cap {effective_cap}"
            ),
        )

    if req_weight > rem_weight + 1e-9:
        return PackingQuotaDecision(
            lot_id=spec.lot_id,
            origin_hub=spec.origin_hub,
            dest_hub=spec.dest_hub,
            passed=False,
            required_cartons=req_cartons,
            required_weight_kg=req_weight,
            effective_carton_cap=effective_cap,
            remaining_weight_kg=rem_weight,
            reason_code="QUOTA_WEIGHT_OVERFLOW",
            reason_detail=(
                f"Required cold-chain weight {req_weight:.1f}kg exceeds remaining {rem_weight:.1f}kg"
            ),
        )

    return PackingQuotaDecision(
        lot_id=spec.lot_id,
        origin_hub=spec.origin_hub,
        dest_hub=spec.dest_hub,
        passed=True,
        required_cartons=req_cartons,
        required_weight_kg=req_weight,
        effective_carton_cap=effective_cap,
        remaining_weight_kg=rem_weight,
        reason_code="QUOTA_OK",
        reason_detail=f"Fits {req_cartons}/{effective_cap} cartons and {req_weight:.1f}/{rem_weight:.1f}kg",
    )


def evaluate_batch_packing_quota(
    specs: Sequence[PackingCandidateSpec],
    quota_map: Mapping[tuple[str, str], RouteCargoQuota],
    *,
    default_max_cartons: int = 18,
    default_max_weight_kg: float = 240.0,
) -> PackingFilterOutcome:
    if not specs:
        return PackingFilterOutcome(
            passed_lot_ids=(),
            dropped_decisions=(),
            all_decisions=(),
            status_code=METRIC_STATUS_EMPTY_RECALL_POOL,
        )

    decisions = [
        evaluate_single_packing_quota(
            spec,
            quota_map,
            default_max_cartons=default_max_cartons,
            default_max_weight_kg=default_max_weight_kg,
        )
        for spec in specs
    ]
    passed = tuple(d.lot_id for d in decisions if d.passed)
    dropped = tuple(d for d in decisions if not d.passed)
    status = METRIC_STATUS_OK if passed else METRIC_STATUS_ZERO_DELIVERABLE
    return PackingFilterOutcome(
        passed_lot_ids=passed,
        dropped_decisions=dropped,
        all_decisions=tuple(decisions),
        status_code=status,
    )


def compute_safe_ranking_metrics(
    deliverable_lot_ids: Sequence[str],
    relevant_lot_ids: Sequence[str],
    *,
    recalled_count: int,
    top_k: int = 5,
) -> DegradedQualityMetrics:
    """ guard: compute Precision/Recall/F1/NDCG@K safely without ZeroDivisionError or fake 1.0."""
    k = max(1, int(top_k))
    top_pred = list(deliverable_lot_ids[:k])
    rel_set = {str(item) for item in relevant_lot_ids if str(item)}

    if recalled_count <= 0:
        return DegradedQualityMetrics(
            status_code=METRIC_STATUS_EMPTY_RECALL_POOL,
            top_k=k,
            recalled_count=0,
            deliverable_count=0,
            relevant_count=len(rel_set),
            hit_count=0,
            precision_at_k=None,
            recall_at_k=None,
            f1_at_k=None,
            ndcg_at_k=None,
            empty_query_flag=True,
            note="No candidates recalled from upstream channels; ranking metrics undefined",
        )

    if not rel_set:
        return DegradedQualityMetrics(
            status_code=METRIC_STATUS_EMPTY_GROUND_TRUTH,
            top_k=k,
            recalled_count=recalled_count,
            deliverable_count=len(deliverable_lot_ids),
            relevant_count=0,
            hit_count=0,
            precision_at_k=None,
            recall_at_k=None,
            f1_at_k=None,
            ndcg_at_k=None,
            empty_query_flag=True,
            note="Ground-truth relevant set is empty; avoid 0/0 or inflated accuracy",
        )

    if not top_pred:
        return DegradedQualityMetrics(
            status_code=METRIC_STATUS_ZERO_DELIVERABLE,
            top_k=k,
            recalled_count=recalled_count,
            deliverable_count=0,
            relevant_count=len(rel_set),
            hit_count=0,
            precision_at_k=0.0,
            recall_at_k=0.0,
            f1_at_k=0.0,
            ndcg_at_k=0.0,
            empty_query_flag=True,
            note="All recalled lots intercepted by fulfillment/quota gates; zero-deliverable degradation",
        )

    hits = [1 if lot_id in rel_set else 0 for lot_id in top_pred]
    hit_count = sum(hits)
    precision = float(hit_count) / float(len(top_pred))
    recall = float(hit_count) / float(len(rel_set))
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0

    dcg = sum(
        (1.0 / math.log2(idx + 2.0)) for idx, rel_flag in enumerate(hits) if rel_flag > 0
    )
    ideal_hits = min(len(rel_set), k)
    idcg = sum(1.0 / math.log2(idx + 2.0) for idx in range(ideal_hits))
    ndcg = (dcg / idcg) if idcg > 0.0 else 0.0

    return DegradedQualityMetrics(
        status_code=METRIC_STATUS_OK,
        top_k=k,
        recalled_count=recalled_count,
        deliverable_count=len(deliverable_lot_ids),
        relevant_count=len(rel_set),
        hit_count=hit_count,
        precision_at_k=precision,
        recall_at_k=recall,
        f1_at_k=f1,
        ndcg_at_k=ndcg,
        empty_query_flag=False,
        note=f"Evaluated top-{len(top_pred)} deliverable lots against {len(rel_set)} relevant targets",
    )
