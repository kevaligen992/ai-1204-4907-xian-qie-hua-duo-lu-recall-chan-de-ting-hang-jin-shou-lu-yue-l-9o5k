"""Fulfillment-aware bouquet reranker with IPS position debiasing and fingerprint cache invalidation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping, Sequence

from ..core.coldchain_db import compute_payload_digest
from ..floral_query_matcher.contracts import (
    FloralLotProfile,
    FloristSearchQuery,
    MultiChannelRecallBundle,
)
from ..flight_route_gate.contracts import ACTION_DELAY_CAP, FlightRouteDecision
from ..hybrid_flower_fusion.contracts import CalibratedCandidate, FusionOutcome
from ..packing_quota_filter.contracts import PackingCandidateSpec
from ..vase_life_embargo.contracts import EmbargoLookupDecision
from .contracts import (
    DROP_CAT_FLIGHT_SUSPENDED,
    DROP_CAT_PACKING_QUOTA,
    DROP_CAT_VASE_EMBARGO,
    DeliverableBouquetOffer,
    DroppedLotRecord,
    PositionDebiasParams,
    RankedBouquetResult,
)


def validate_stage_dag(stage_dependencies: Mapping[str, Sequence[str]]) -> list[str]:
    """ guard: detect dependency cycles across feature/ranking stages via topological DFS."""
    state: dict[str, int] = {}
    stack: list[str] = []
    topo_order: list[str] = []

    def dfs(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for dep in sorted(stage_dependencies.get(node, ())):
            dep_state = state.get(dep, 0)
            if dep_state == 1:
                idx = stack.index(dep)
                cycle_path = " -> ".join(stack[idx:] + [dep])
                raise ValueError(f"Cyclic pipeline stage dependency detected: {cycle_path}")
            if dep_state == 0:
                dfs(dep)
        stack.pop()
        state[node] = 2
        topo_order.append(node)

    for stage in sorted(stage_dependencies.keys()):
        if state.get(stage, 0) == 0:
            dfs(stage)
    return topo_order


def compute_ips_position_boost(
    exposure_rank: int,
    historical_ctr: float,
    params: PositionDebiasParams,
) -> tuple[float, float]:
    """ IPS debiasing: uplift quality tail cultivars suppressed by low historical exposure."""
    rank_clamped = max(1, int(exposure_rank))
    raw_propensity = 1.0 / (float(rank_clamped) ** params.ips_eta)
    propensity = max(params.propensity_floor, min(1.0, raw_propensity))
    debiased_ctr = max(0.0, float(historical_ctr)) / propensity
    boost = min(params.max_boost_ratio, 1.0 + params.debias_weight * debiased_ctr)
    return propensity, boost


@dataclass
class _CacheEntry:
    cache_key: str
    embargo_fingerprint: str
    route_fingerprint: str
    policy_fingerprint: str
    result: RankedBouquetResult


class RecallFingerprintCache:
    """ cache guard: binds cached rankings to code, policy, embargo, route, and quota digests."""

    def __init__(self) -> None:
        self._entries: dict[str, _CacheEntry] = {}

    @staticmethod
    def build_cache_key(
        *,
        code_version: str,
        query_digest: str,
        policy_fingerprint: str,
        embargo_fingerprint: str,
        route_fingerprint: str,
        quota_fingerprint: str,
    ) -> str:
        return compute_payload_digest(
            {
                "code_version": code_version,
                "query_digest": query_digest,
                "policy_fingerprint": policy_fingerprint,
                "embargo_fingerprint": embargo_fingerprint,
                "route_fingerprint": route_fingerprint,
                "quota_fingerprint": quota_fingerprint,
            }
        )[:24]

    def lookup(
        self,
        query_id: str,
        cache_key: str,
        *,
        embargo_fingerprint: str,
        route_fingerprint: str,
        policy_fingerprint: str,
    ) -> tuple[RankedBouquetResult | None, str | None]:
        existing = self._entries.get(query_id)
        if existing is None:
            return None, None
        if existing.cache_key == cache_key:
            hit_copy = replace(
                existing.result,
                cache_status="HIT",
                invalidated_reason=None,
            )
            return hit_copy, None

        reasons: list[str] = []
        if existing.embargo_fingerprint != embargo_fingerprint:
            reasons.append("embargo_fingerprint_changed")
        if existing.route_fingerprint != route_fingerprint:
            reasons.append("route_fingerprint_changed")
        if existing.policy_fingerprint != policy_fingerprint:
            reasons.append("policy_fingerprint_changed")
        if not reasons:
            reasons.append("query_or_quota_fingerprint_changed")
        return None, ",".join(reasons)

    def store(
        self,
        query_id: str,
        entry: _CacheEntry,
    ) -> None:
        self._entries[query_id] = entry

    def invalidate_all(self) -> int:
        cleared = len(self._entries)
        self._entries.clear()
        return cleared

    def size(self) -> int:
        return len(self._entries)


def assemble_fulfillment_ranking(
    *,
    run_id: str,
    query: FloristSearchQuery,
    recall_bundle: MultiChannelRecallBundle,
    fusion_outcome: FusionOutcome,
    embargo_decisions: Mapping[str, EmbargoLookupDecision],
    route_decisions: Mapping[str, FlightRouteDecision],
    packing_specs: Mapping[str, PackingCandidateSpec],
    packing_results: Mapping[str, object],
    debias_params: PositionDebiasParams,
    softmax_fn,
    logit_temperature: float,
    metrics_fn,
    top_k: int,
    cache_key: str,
    cache_status: str,
    invalidated_reason: str | None,
    embargo_fingerprint: str,
    route_fingerprint: str,
    policy_fingerprint: str,
) -> RankedBouquetResult:
    """Gate every fused candidate in order (embargo -> flight -> quota), rerank deliverable lots with IPS."""
    dropped: list[DroppedLotRecord] = []
    route_conflicts: list[dict[str, object]] = []
    seen_conflict_routes: set[str] = set()
    surviving: list[tuple[CalibratedCandidate, FloralLotProfile, FlightRouteDecision, object]] = []

    for candidate in fusion_outcome.candidates:
        lot = recall_bundle.eligible_lots[candidate.lot_id]
        emb_dec = embargo_decisions[lot.lot_id]
        if emb_dec.embargoed:
            dropped.append(
                DroppedLotRecord(
                    lot_id=lot.lot_id,
                    cultivar_code=lot.cultivar_code,
                    origin_hub=lot.origin_hub,
                    dest_hub=query.dest_hub.upper(),
                    drop_category=DROP_CAT_VASE_EMBARGO,
                    reason_code=emb_dec.decay_grade or "VASE_EMBARGOED",
                    reason_detail=emb_dec.reason,
                    pre_gate_fused_score=candidate.blended_score,
                    upstream_ref_id=emb_dec.matched_version_id,
                )
            )
            continue

        route_dec = route_decisions[lot.origin_hub.upper()]
        if route_dec.conflict_report is not None and lot.origin_hub.upper() not in seen_conflict_routes:
            seen_conflict_routes.add(lot.origin_hub.upper())
            route_conflicts.append(route_dec.conflict_report.to_dict())

        if not route_dec.deliverable:
            dropped.append(
                DroppedLotRecord(
                    lot_id=lot.lot_id,
                    cultivar_code=lot.cultivar_code,
                    origin_hub=lot.origin_hub,
                    dest_hub=query.dest_hub.upper(),
                    drop_category=DROP_CAT_FLIGHT_SUSPENDED,
                    reason_code=route_dec.reason_code,
                    reason_detail=route_dec.reason_detail,
                    pre_gate_fused_score=candidate.blended_score,
                    upstream_ref_id=route_dec.winning_rule_id,
                )
            )
            continue

        pack_dec = packing_results[lot.lot_id]
        if not pack_dec.passed:
            dropped.append(
                DroppedLotRecord(
                    lot_id=lot.lot_id,
                    cultivar_code=lot.cultivar_code,
                    origin_hub=lot.origin_hub,
                    dest_hub=query.dest_hub.upper(),
                    drop_category=DROP_CAT_PACKING_QUOTA,
                    reason_code=pack_dec.reason_code,
                    reason_detail=pack_dec.reason_detail,
                    pre_gate_fused_score=candidate.blended_score,
                    upstream_ref_id=f"{lot.origin_hub}->{query.dest_hub.upper()}",
                )
            )
            continue

        surviving.append((candidate, lot, route_dec, pack_dec))

    scored_deliverables: list[tuple[float, CalibratedCandidate, FloralLotProfile, FlightRouteDecision, object, float, float, float]] = []
    for candidate, lot, route_dec, pack_dec in surviving:
        propensity, ips_boost = compute_ips_position_boost(
            lot.historical_exposure_rank,
            lot.historical_ctr,
            debias_params,
        )
        delay_factor = (
            debias_params.delay_penalty_factor
            if route_dec.action == ACTION_DELAY_CAP
            else 1.0
        )
        final_score = candidate.blended_score * ips_boost * delay_factor
        scored_deliverables.append(
            (final_score, candidate, lot, route_dec, pack_dec, propensity, ips_boost, delay_factor)
        )

    scored_deliverables.sort(key=lambda row: (-row[0], row[1].lot_id))
    deliverable_posteriors = (
        softmax_fn([row[0] * 10.0 for row in scored_deliverables], temperature=logit_temperature)
        if scored_deliverables
        else ()
    )

    offers = tuple(
        DeliverableBouquetOffer(
            lot_id=lot.lot_id,
            cultivar_code=lot.cultivar_code,
            cultivar_name=lot.cultivar_name,
            origin_hub=lot.origin_hub,
            dest_hub=query.dest_hub.upper(),
            final_rank=idx,
            pre_gate_rank=candidate.fused_rank,
            blended_fusion_score=candidate.blended_score,
            ips_propensity=propensity,
            ips_boost_factor=ips_boost,
            route_action=route_dec.action,
            delay_factor=delay_factor,
            final_score=final_score,
            deliverable_posterior=deliverable_posteriors[idx - 1],
            required_cartons=pack_dec.required_cartons,
            required_weight_kg=pack_dec.required_weight_kg,
        )
        for idx, (
            final_score,
            candidate,
            lot,
            route_dec,
            pack_dec,
            propensity,
            ips_boost,
            delay_factor,
        ) in enumerate(scored_deliverables, start=1)
    )

    metrics = metrics_fn(
        deliverable_lot_ids=[o.lot_id for o in offers],
        relevant_lot_ids=query.relevant_lot_ids,
        recalled_count=len(fusion_outcome.candidates),
        top_k=top_k,
    )

    return RankedBouquetResult(
        run_id=run_id,
        query_id=query.query_id,
        florist_id=query.florist_id,
        dest_hub=query.dest_hub.upper(),
        as_of_ts=query.query_ts,
        recalled_count=len(fusion_outcome.candidates),
        deliverable_offers=offers,
        dropped_lots=tuple(dropped),
        metrics=metrics.to_dict(),
        cache_key=cache_key,
        cache_status=cache_status,
        invalidated_reason=invalidated_reason,
        embargo_fingerprint=embargo_fingerprint,
        route_fingerprint=route_fingerprint,
        policy_fingerprint=policy_fingerprint,
        route_conflicts=tuple(route_conflicts),
    )
