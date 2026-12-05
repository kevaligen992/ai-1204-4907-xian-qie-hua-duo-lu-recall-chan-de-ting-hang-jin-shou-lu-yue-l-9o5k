"""Public service facade for M6 bouquet_recall_ranker."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..core.coldchain_db import compute_payload_digest
from ..floral_query_matcher.contracts import (
    FloristSearchQuery,
    MultiChannelRecallBundle,
)
from ..flight_route_gate.service import FlightRouteGateService
from ..hybrid_flower_fusion.contracts import FusionHyperParams
from ..hybrid_flower_fusion.service import HybridFlowerFusionService
from ..packing_quota_filter.contracts import PackingCandidateSpec
from ..packing_quota_filter.service import PackingQuotaFilterService
from ..vase_life_embargo.service import VaseLifeEmbargoService
from .contracts import PositionDebiasParams, RankedBouquetResult
from .fulfillment_ranker import (
    RecallFingerprintCache,
    _CacheEntry,
    assemble_fulfillment_ranking,
    validate_stage_dag,
)

DEFAULT_STAGE_DAG: dict[str, tuple[str, ...]] = {
    "floral_query_matcher": (),
    "vase_life_embargo": (),
    "flight_route_gate": ("vase_life_embargo",),
    "packing_quota_filter": (),
    "hybrid_flower_fusion": ("floral_query_matcher",),
    "bouquet_recall_ranker": (
        "hybrid_flower_fusion",
        "vase_life_embargo",
        "flight_route_gate",
        "packing_quota_filter",
    ),
    "floral_drop_ledger": ("bouquet_recall_ranker",),
}


class BouquetRecallRankerService:
    """Recomputes deliverable bouquet scores with IPS debiasing and fingerprint-driven cache invalidation."""

    def __init__(
        self,
        *,
        fusion_service: HybridFlowerFusionService,
        route_gate_service: FlightRouteGateService,
        embargo_service: VaseLifeEmbargoService,
        quota_service: PackingQuotaFilterService,
        policy: dict[str, Any] | None = None,
    ) -> None:
        self._fusion = fusion_service
        self._route_gate = route_gate_service
        self._embargo = embargo_service
        self._quota = quota_service
        self._policy = dict(policy or {})
        self._debias_params = PositionDebiasParams.from_policy(self._policy)
        self._cache = RecallFingerprintCache()
        self._run_seq = 0
        self._stage_order = validate_stage_dag(DEFAULT_STAGE_DAG)

    @property
    def stage_order(self) -> tuple[str, ...]:
        return tuple(self._stage_order)

    def update_policy(self, new_policy: dict[str, Any]) -> None:
        self._policy = dict(new_policy)
        self._debias_params = PositionDebiasParams.from_policy(self._policy)
        self._fusion = HybridFlowerFusionService(self._policy)

    @staticmethod
    def verify_stage_dag(graph: Mapping[str, Sequence[str]]) -> list[str]:
        return validate_stage_dag(graph)

    def cache_size(self) -> int:
        return self._cache.size()

    def _current_policy_fingerprint(self) -> str:
        return compute_payload_digest(
            {
                "fusion": self._fusion.params.to_dict(),
                "debias": self._debias_params.to_dict(),
                "evaluation": self._policy.get("evaluation", {"default_k": 5}),
            }
        )[:20]

    def _current_quota_fingerprint(self) -> str:
        quotas = [q.to_dict() for q in self._quota.list_route_quotas()]
        return compute_payload_digest({"quotas": quotas})[:20]

    def snapshot_gate_fingerprints(self, *, top_k: int | None = None) -> dict[str, str]:
        """Expose the exact upstream digests used by a ranking run for version binding.

        M8 morning-market sourcing calls this before/after a run so that a sourcing version
        can bind itself to one immutable set of embargo/route/quota/policy facts. The policy
        digest mirrors ``rank_deliverable_bouquets`` (including the effective top-k).
        """
        embargo_fp = self._embargo.active_fingerprint()
        # Keep flight gate schedule synchronized with latest embargo fingerprint before lookup.
        self._route_gate.sync_embargo_fingerprint(embargo_fp)
        active_fusion = self._fusion.params
        effective_top_k = top_k or int(
            self._policy.get("evaluation", {}).get("default_k", 5)
        )
        policy_fp = compute_payload_digest(
            {
                "fusion": active_fusion.to_dict(),
                "debias": self._debias_params.to_dict(),
                "top_k": effective_top_k,
            }
        )[:20]
        return {
            "embargo_fingerprint": embargo_fp,
            "route_fingerprint": self._route_gate.active_fingerprint(),
            "quota_fingerprint": self._current_quota_fingerprint(),
            "policy_fingerprint": policy_fp,
        }

    def rank_deliverable_bouquets(
        self,
        query: FloristSearchQuery,
        recall_bundle: MultiChannelRecallBundle,
        *,
        override_fusion_params: FusionHyperParams | None = None,
        top_k: int | None = None,
        run_id_override: str | None = None,
    ) -> RankedBouquetResult:
        embargo_fp = self._embargo.active_fingerprint()
        # Keep flight gate schedule synchronized with latest embargo fingerprint before lookup.
        self._route_gate.sync_embargo_fingerprint(embargo_fp)
        route_fp = self._route_gate.active_fingerprint()

        active_fusion = override_fusion_params or self._fusion.params
        policy_fp = compute_payload_digest(
            {
                "fusion": active_fusion.to_dict(),
                "debias": self._debias_params.to_dict(),
                "top_k": top_k or int(self._policy.get("evaluation", {}).get("default_k", 5)),
            }
        )[:20]
        quota_fp = self._current_quota_fingerprint()
        code_ver = str(self._policy.get("code_version", "flower_cold_recall-1.0.0"))
        query_digest = compute_payload_digest(
            {
                "query": query.to_dict(),
                "recalled_lots": recall_bundle.all_recalled_lot_ids(),
            }
        )[:20]

        cache_key = self._cache.build_cache_key(
            code_version=code_ver,
            query_digest=query_digest,
            policy_fingerprint=policy_fp,
            embargo_fingerprint=embargo_fp,
            route_fingerprint=route_fp,
            quota_fingerprint=quota_fp,
        )

        cached_hit, invalidated_reason = self._cache.lookup(
            query.query_id,
            cache_key,
            embargo_fingerprint=embargo_fp,
            route_fingerprint=route_fp,
            policy_fingerprint=policy_fp,
        )
        if cached_hit is not None:
            return cached_hit

        self._run_seq += 1
        run_id = run_id_override or f"RUN-{query.query_id}-{self._run_seq:04d}"
        fusion_outcome = self._fusion.fuse_bundle(
            recall_bundle,
            override_params=override_fusion_params,
        )

        embargo_decisions = {}
        route_decisions = {}
        packing_specs = {}
        packing_results = {}

        for candidate in fusion_outcome.candidates:
            lot = recall_bundle.eligible_lots[candidate.lot_id]
            embargo_decisions[lot.lot_id] = self._embargo.evaluate_lot(
                lot_id=lot.lot_id,
                as_of_ts=query.query_ts,
                base_vase_hours=lot.base_vase_hours,
                min_vase_hours=query.min_vase_hours,
            )
            origin_key = lot.origin_hub.upper()
            if origin_key not in route_decisions:
                route_decisions[origin_key] = self._route_gate.evaluate_route(
                    origin_hub=origin_key,
                    dest_hub=query.dest_hub.upper(),
                    as_of_ts=query.query_ts,
                )
            route_dec = route_decisions[origin_key]
            spec = PackingCandidateSpec(
                lot_id=lot.lot_id,
                origin_hub=origin_key,
                dest_hub=query.dest_hub.upper(),
                available_stems=lot.available_stems,
                stems_per_carton=lot.stems_per_carton,
                weight_kg_per_carton=lot.weight_kg_per_carton,
                requested_stems=query.requested_stems,
                route_max_cartons_override=route_dec.max_cartons_override,
            )
            packing_specs[lot.lot_id] = spec
            packing_results[lot.lot_id] = self._quota.evaluate_candidate(spec)

        eval_k = top_k or int(self._policy.get("evaluation", {}).get("default_k", 5))
        cache_status = "MISS_INVALIDATED" if invalidated_reason else "MISS_COLD"

        result = assemble_fulfillment_ranking(
            run_id=run_id,
            query=query,
            recall_bundle=recall_bundle,
            fusion_outcome=fusion_outcome,
            embargo_decisions=embargo_decisions,
            route_decisions=route_decisions,
            packing_specs=packing_specs,
            packing_results=packing_results,
            debias_params=self._debias_params,
            softmax_fn=self._fusion.softmax,
            logit_temperature=active_fusion.logit_temperature,
            metrics_fn=self._quota.evaluate_metrics,
            top_k=eval_k,
            cache_key=cache_key,
            cache_status=cache_status,
            invalidated_reason=invalidated_reason,
            embargo_fingerprint=embargo_fp,
            route_fingerprint=route_fp,
            policy_fingerprint=policy_fp,
        )

        self._cache.store(
            query.query_id,
            _CacheEntry(
                cache_key=cache_key,
                embargo_fingerprint=embargo_fp,
                route_fingerprint=route_fp,
                policy_fingerprint=policy_fp,
                result=result,
            ),
        )
        return result
