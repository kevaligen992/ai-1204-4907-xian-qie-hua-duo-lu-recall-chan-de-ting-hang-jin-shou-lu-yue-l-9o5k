"""Unit tests for M1 floral_query_matcher including  point-in-time leakage isolation."""

from __future__ import annotations

import unittest

from flower_cold_recall.floral_query_matcher import (
    CHANNEL_FLORIST_REPURCHASE,
    CHANNEL_VARIETY_BM25,
    CHANNEL_VASE_SEMANTIC,
    FloralLotProfile,
    FloralQueryMatcherService,
    FloristOrderHistory,
    FloristSearchQuery,
)


def _sample_lots() -> list[FloralLotProfile]:
    return [
        FloralLotProfile(
            lot_id="LOT-A",
            cultivar_code="ROSE-CAROLA-A",
            cultivar_name="卡罗拉红玫瑰",
            color="深红",
            grade="A级",
            origin_hub="KMG",
            harvest_ts="2026-12-03T18:00:00Z",
            stems_per_bunch=20,
            available_stems=1000,
            weight_kg_per_carton=14.0,
            stems_per_carton=200,
            base_vase_hours=144.0,
            semantic_vec=(0.95, 0.12, 0.08, 0.90),
            tags=("红玫瑰", "卡罗拉", "婚礼", "长花期"),
        ),
        FloralLotProfile(
            lot_id="LOT-B",
            cultivar_code="LILY-SORBONNE-A",
            cultivar_name="索邦粉百合",
            color="粉白",
            grade="A级",
            origin_hub="KMG",
            harvest_ts="2026-12-03T20:00:00Z",
            stems_per_bunch=10,
            available_stems=600,
            weight_kg_per_carton=15.0,
            stems_per_carton=120,
            base_vase_hours=168.0,
            semantic_vec=(0.15, 0.92, 0.70, 0.85),
            tags=("粉百合", "索邦", "开业"),
        ),
        FloralLotProfile(
            lot_id="LOT-C",
            cultivar_code="ROSE-CAPPUC-A",
            cultivar_name="卡布奇诺玫瑰",
            color="焦糖",
            grade="A级",
            origin_hub="YXI",
            harvest_ts="2026-12-03T21:00:00Z",
            stems_per_bunch=20,
            available_stems=800,
            weight_kg_per_carton=13.5,
            stems_per_carton=200,
            base_vase_hours=132.0,
            semantic_vec=(0.82, 0.35, 0.20, 0.82),
            tags=("玫瑰", "复古", "婚礼"),
        ),
    ]


def _sample_orders() -> list[FloristOrderHistory]:
    return [
        FloristOrderHistory(
            florist_id="FL-01",
            lot_id="LOT-A",
            cultivar_code="ROSE-CAROLA-A",
            stems=300,
            order_ts="2026-12-02T10:00:00Z",
        ),
        FloristOrderHistory(
            florist_id="FL-01",
            lot_id="LOT-C",
            cultivar_code="ROSE-CAPPUC-A",
            stems=220,
            order_ts="2026-12-03T12:00:00Z",
        ),
        FloristOrderHistory(
            florist_id="FL-02",
            lot_id="LOT-B",
            cultivar_code="LILY-SORBONNE-A",
            stems=150,
            order_ts="2026-12-01T08:00:00Z",
        ),
    ]


class TestFloralQueryMatcher(unittest.TestCase):
    def setUp(self) -> None:
        self.service = FloralQueryMatcherService()
        self.query = FloristSearchQuery(
            query_id="Q-M1-01",
            florist_id="FL-01",
            query_text="红玫瑰 婚礼 卡罗拉",
            preferred_colors=("深红",),
            dest_hub="SHA",
            requested_stems=400,
            min_vase_hours=72.0,
            query_ts="2026-12-04T08:00:00Z",
            query_vec=(0.94, 0.15, 0.10, 0.88),
        )

    def test_three_channels_populated_deterministically(self) -> None:
        bundle = self.service.recall(self.query, _sample_lots(), _sample_orders())
        self.assertIn(CHANNEL_VARIETY_BM25, bundle.channel_hits)
        self.assertIn(CHANNEL_VASE_SEMANTIC, bundle.channel_hits)
        self.assertIn(CHANNEL_FLORIST_REPURCHASE, bundle.channel_hits)
        self.assertEqual(bundle.channel_hits[CHANNEL_VARIETY_BM25][0].lot_id, "LOT-A")
        self.assertEqual(bundle.channel_hits[CHANNEL_VASE_SEMANTIC][0].lot_id, "LOT-A")

    def test_future_harvest_and_order_leakage_isolation(self) -> None:
        """adding future harvested lots or future orders must not alter historical scores or IDF."""
        baseline = self.service.recall(self.query, _sample_lots(), _sample_orders())

        future_lot = FloralLotProfile(
            lot_id="LOT-FUTURE-99",
            cultivar_code="ROSE-CAROLA-A",
            cultivar_name="未来卡罗拉红玫瑰",
            color="深红",
            grade="特级",
            origin_hub="KMG",
            harvest_ts="2026-12-04T08:00:00Z",  # exact query_ts or later -> excluded
            stems_per_bunch=20,
            available_stems=5000,
            weight_kg_per_carton=14.0,
            stems_per_carton=200,
            base_vase_hours=180.0,
            semantic_vec=(0.99, 0.10, 0.05, 0.99),
            tags=("红玫瑰", "卡罗拉", "婚礼"),
        )
        future_order = FloristOrderHistory(
            florist_id="FL-01",
            lot_id="LOT-C",
            cultivar_code="ROSE-CAPPUC-A",
            stems=9000,
            order_ts="2026-12-05T10:00:00Z",
        )
        with_future = self.service.recall(
            self.query,
            _sample_lots() + [future_lot],
            _sample_orders() + [future_order],
        )

        self.assertEqual(with_future.excluded_future_lot_ids, ("LOT-FUTURE-99",))
        self.assertEqual(with_future.excluded_future_order_count, 1)
        self.assertEqual(baseline.idf_snapshot, with_future.idf_snapshot)
        for ch_name in (
            CHANNEL_VARIETY_BM25,
            CHANNEL_VASE_SEMANTIC,
            CHANNEL_FLORIST_REPURCHASE,
        ):
            self.assertEqual(
                [(h.lot_id, round(h.raw_score, 10)) for h in baseline.channel_hits[ch_name]],
                [(h.lot_id, round(h.raw_score, 10)) for h in with_future.channel_hits[ch_name]],
            )

    def test_timezone_offset_equivalence_for_cutoff(self) -> None:
        # 2026-12-04T16:00:00+08:00 == 2026-12-04T08:00:00Z -> must be treated as not strictly before cutoff
        tz_future_lot = FloralLotProfile(
            lot_id="LOT-TZ-EQ",
            cultivar_code="ROSE-CAROLA-A",
            cultivar_name="时区临界玫瑰",
            color="深红",
            grade="A级",
            origin_hub="KMG",
            harvest_ts="2026-12-04T16:00:00+08:00",
            stems_per_bunch=20,
            available_stems=500,
            weight_kg_per_carton=14.0,
            stems_per_carton=200,
            base_vase_hours=120.0,
            semantic_vec=(0.90, 0.10, 0.10, 0.90),
            tags=("红玫瑰",),
        )
        bundle = self.service.recall(self.query, _sample_lots() + [tz_future_lot], _sample_orders())
        self.assertIn("LOT-TZ-EQ", bundle.excluded_future_lot_ids)
        self.assertNotIn("LOT-TZ-EQ", bundle.eligible_lots)

    def test_empty_catalog_returns_empty_channels_cleanly(self) -> None:
        bundle = self.service.recall(self.query, [], _sample_orders())
        self.assertEqual(bundle.all_recalled_lot_ids(), [])
        for hits in bundle.channel_hits.values():
            self.assertEqual(hits, ())

    def test_florist_personal_repurchase_outweighs_other_florists(self) -> None:
        bundle = self.service.recall(self.query, _sample_lots(), _sample_orders())
        rep_hits = bundle.channel_hits[CHANNEL_FLORIST_REPURCHASE]
        top_two = {rep_hits[0].lot_id, rep_hits[1].lot_id}
        self.assertEqual(top_two, {"LOT-A", "LOT-C"})
        self.assertEqual(rep_hits[-1].lot_id, "LOT-B")

    def test_recall_from_dict_payload_roundtrip(self) -> None:
        lots_raw = [lot.to_dict() for lot in _sample_lots()]
        orders_raw = [
            {
                "florist_id": o.florist_id,
                "lot_id": o.lot_id,
                "cultivar_code": o.cultivar_code,
                "stems": o.stems,
                "order_ts": o.order_ts,
            }
            for o in _sample_orders()
        ]
        bundle = self.service.recall_from_payload(self.query.to_dict(), lots_raw, orders_raw)
        serialized = bundle.to_dict()
        self.assertEqual(serialized["query_id"], "Q-M1-01")
        self.assertGreaterEqual(serialized["recalled_lot_count"], 2)


if __name__ == "__main__":
    unittest.main()
