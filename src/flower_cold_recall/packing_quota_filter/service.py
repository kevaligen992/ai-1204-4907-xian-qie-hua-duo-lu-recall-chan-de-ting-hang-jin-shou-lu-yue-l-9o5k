"""Public service facade for M5 packing_quota_filter."""

from __future__ import annotations

from typing import Any, Sequence

from .contracts import (
    DegradedQualityMetrics,
    PackingCandidateSpec,
    PackingFilterOutcome,
    PackingQuotaDecision,
    RouteCargoQuota,
)
from .quota_evaluator import (
    compute_safe_ranking_metrics,
    evaluate_batch_packing_quota,
    evaluate_single_packing_quota,
)


class PackingQuotaFilterService:
    """Validates cold-chain carton & cargo weight quotas and computes zero-safe ranking metrics."""

    def __init__(
        self,
        route_quotas: Sequence[RouteCargoQuota] = (),
        *,
        default_max_cartons: int = 18,
        default_max_weight_kg: float = 240.0,
    ) -> None:
        self._default_max_cartons = max(1, int(default_max_cartons))
        self._default_max_weight_kg = max(1.0, float(default_max_weight_kg))
        self._quota_map: dict[tuple[str, str], RouteCargoQuota] = {}
        self.set_route_quotas(route_quotas)

    def set_route_quotas(self, route_quotas: Sequence[RouteCargoQuota]) -> None:
        self._quota_map = {
            (q.origin_hub.upper(), q.dest_hub.upper()): q for q in route_quotas
        }

    def load_quotas_from_payload(self, payloads: Sequence[dict[str, Any]]) -> None:
        self.set_route_quotas([RouteCargoQuota.from_dict(item) for item in payloads])

    def list_route_quotas(self) -> list[RouteCargoQuota]:
        return [self._quota_map[k] for k in sorted(self._quota_map)]

    def evaluate_candidate(self, spec: PackingCandidateSpec) -> PackingQuotaDecision:
        return evaluate_single_packing_quota(
            spec,
            self._quota_map,
            default_max_cartons=self._default_max_cartons,
            default_max_weight_kg=self._default_max_weight_kg,
        )

    def filter_candidates(
        self,
        specs: Sequence[PackingCandidateSpec],
    ) -> PackingFilterOutcome:
        return evaluate_batch_packing_quota(
            specs,
            self._quota_map,
            default_max_cartons=self._default_max_cartons,
            default_max_weight_kg=self._default_max_weight_kg,
        )

    def filter_from_payload(
        self,
        specs_payload: Sequence[dict[str, Any]],
        quotas_payload: Sequence[dict[str, Any]] | None = None,
    ) -> PackingFilterOutcome:
        if quotas_payload is not None:
            self.load_quotas_from_payload(quotas_payload)
        specs = [PackingCandidateSpec.from_dict(item) for item in specs_payload]
        return self.filter_candidates(specs)

    @staticmethod
    def evaluate_metrics(
        deliverable_lot_ids: Sequence[str],
        relevant_lot_ids: Sequence[str],
        *,
        recalled_count: int,
        top_k: int = 5,
    ) -> DegradedQualityMetrics:
        return compute_safe_ranking_metrics(
            deliverable_lot_ids=deliverable_lot_ids,
            relevant_lot_ids=relevant_lot_ids,
            recalled_count=recalled_count,
            top_k=top_k,
        )
