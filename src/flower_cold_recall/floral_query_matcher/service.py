"""Public service facade for M1 floral_query_matcher."""

from __future__ import annotations

from typing import Any, Sequence

from .channel_retriever import (
    compute_past_only_bm25_channel,
    compute_repurchase_collab_channel,
    compute_vase_semantic_channel,
    filter_point_in_time_lots,
    filter_point_in_time_orders,
)
from .contracts import (
    CHANNEL_FLORIST_REPURCHASE,
    CHANNEL_VARIETY_BM25,
    CHANNEL_VASE_SEMANTIC,
    FloralLotProfile,
    FloristOrderHistory,
    FloristSearchQuery,
    MultiChannelRecallBundle,
)


class FloralQueryMatcherService:
    """Executes point-in-time three-channel floral sourcing recall."""

    def __init__(self, channel_policy: dict[str, Any] | None = None) -> None:
        self._policy = channel_policy or {}

    def _channel_cfg(self, name: str) -> dict[str, Any]:
        return dict(self._policy.get(name, {}))

    def recall(
        self,
        query: FloristSearchQuery,
        catalog_lots: Sequence[FloralLotProfile],
        order_history: Sequence[FloristOrderHistory],
    ) -> MultiChannelRecallBundle:
        eligible_lots, excluded_future_lots = filter_point_in_time_lots(
            catalog_lots,
            query.query_ts,
        )
        past_orders, excluded_future_orders = filter_point_in_time_orders(
            order_history,
            query.query_ts,
        )

        bm25_cfg = self._channel_cfg(CHANNEL_VARIETY_BM25)
        sem_cfg = self._channel_cfg(CHANNEL_VASE_SEMANTIC)
        rep_cfg = self._channel_cfg(CHANNEL_FLORIST_REPURCHASE)

        bm25_hits, idf_snapshot = compute_past_only_bm25_channel(
            query,
            eligible_lots,
            k1=float(bm25_cfg.get("k1", 1.4)),
            b=float(bm25_cfg.get("b", 0.65)),
            top_n=int(bm25_cfg.get("top_n", 20)),
        )
        semantic_hits = compute_vase_semantic_channel(
            query,
            eligible_lots,
            top_n=int(sem_cfg.get("top_n", 20)),
        )
        repurchase_hits = compute_repurchase_collab_channel(
            query,
            eligible_lots,
            past_orders,
            half_life_days=float(rep_cfg.get("half_life_days", 21.0)),
            top_n=int(rep_cfg.get("top_n", 20)),
        )

        eligible_map = {lot.lot_id: lot for lot in eligible_lots}
        return MultiChannelRecallBundle(
            query_id=query.query_id,
            query_ts=query.query_ts,
            channel_hits={
                CHANNEL_VARIETY_BM25: tuple(bm25_hits),
                CHANNEL_VASE_SEMANTIC: tuple(semantic_hits),
                CHANNEL_FLORIST_REPURCHASE: tuple(repurchase_hits),
            },
            eligible_lots=eligible_map,
            excluded_future_lot_ids=tuple(excluded_future_lots),
            excluded_future_order_count=excluded_future_orders,
            idf_snapshot=idf_snapshot,
        )

    def recall_from_payload(
        self,
        query_payload: dict[str, Any],
        lots_payload: Sequence[dict[str, Any]],
        orders_payload: Sequence[dict[str, Any]],
    ) -> MultiChannelRecallBundle:
        query = FloristSearchQuery.from_dict(query_payload)
        lots = [FloralLotProfile.from_dict(item) for item in lots_payload]
        orders = [FloristOrderHistory.from_dict(item) for item in orders_payload]
        return self.recall(query, lots, orders)
