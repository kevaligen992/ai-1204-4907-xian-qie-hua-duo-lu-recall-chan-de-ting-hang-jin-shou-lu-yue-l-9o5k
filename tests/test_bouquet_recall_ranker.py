"""Unit tests for M6 bouquet_recall_ranker including  IPS debias and  cache invalidation."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from flower_cold_recall.bouquet_recall_ranker import (
    BouquetRecallRankerService,
    DROP_CAT_FLIGHT_SUSPENDED,
    DROP_CAT_PACKING_QUOTA,
    DROP_CAT_VASE_EMBARGO,
)
from flower_cold_recall.core import ColdChainDatabase
from flower_cold_recall.floral_query_matcher import (
    CHANNEL_VARIETY_BM25,
    CHANNEL_VASE_SEMANTIC,
    ChannelHit,
    FloralLotProfile,
    FloristSearchQuery,
    MultiChannelRecallBundle,
)
from flower_cold_recall.flight_route_gate import (
    ACTION_DELAY_CAP,
    ACTION_SUSPEND,
    FlightRouteGateService,
    FlightSuspensionRule,
)
from flower_cold_recall.hybrid_flower_fusion import (
    FusionHyperParams,
    HybridFlowerFusionService,
)
from flower_cold_recall.packing_quota_filter import (
    PackingQuotaFilterService,
    RouteCargoQuota,
)
from flower_cold_recall.vase_life_embargo import (
    EmbargoBatchVersion,
    VaseLifeEmbargoService,
)


def _build_lots_and_bundle() -> tuple[FloristSearchQuery, MultiChannelRecallBundle]:
    lots = {
        "LOT-EMBARGO": FloralLotProfile(
            "LOT-EMBARGO", "R1", "卡罗拉", "深红", "A", "YXI", "2026-12-03T18:00:00Z",
            20, 1000, 14.0, 200, 144.0, (0.9, 0.1), ("红玫瑰",), 1, 0.20,
        ),
        "LOT-FLIGHT": FloralLotProfile(
            "LOT-FLIGHT", "R2", "高原红", "亮红", "A", "KMG", "2026-12-03T18:00:00Z",
            20, 1000, 14.0, 200, 120.0, (0.85, 0.15), ("红玫瑰",), 2, 0.18,
        ),
        "LOT-HEAD": FloralLotProfile(
            "LOT-HEAD", "R3", "雪山白", "纯白", "A", "YXI", "2026-12-03T18:00:00Z",
            20, 1000, 13.0, 200, 130.0, (0.80, 0.20), ("玫瑰",), 1, 0.12,
        ),
        "LOT-TAIL-GEM": FloralLotProfile(
            "LOT-TAIL-GEM", "R4", "卡布奇诺", "焦糖", "A", "CAN", "2026-12-03T18:00:00Z",
            20, 1000, 12.0, 200, 140.0, (0.79, 0.21), ("玫瑰",), 10, 0.22,
        ),
        "LOT-QUOTA-OVER": FloralLotProfile(
            "LOT-QUOTA-OVER", "R5", "小库存玫瑰", "粉红", "A", "CAN", "2026-12-03T18:00:00Z",
            20, 120, 12.0, 200, 120.0, (0.70, 0.30), ("玫瑰",), 3, 0.15,
        ),
    }
    query = FloristSearchQuery(
        query_id="Q-M6-01",
        florist_id="FL-SH-01",
        query_text="红玫瑰 复古",
        preferred_colors=("深红", "焦糖"),
        dest_hub="SHA",
        requested_stems=400,
        min_vase_hours=60.0,
        query_ts="2026-12-04T08:30:00Z",
        query_vec=(0.9, 0.1),
        relevant_lot_ids=("LOT-TAIL-GEM", "LOT-HEAD"),
    )
    bundle = MultiChannelRecallBundle(
        query_id=query.query_id,
        query_ts=query.query_ts,
        channel_hits={
            CHANNEL_VARIETY_BM25: (
                ChannelHit("LOT-EMBARGO", CHANNEL_VARIETY_BM25, 20.0, 1),
                ChannelHit("LOT-FLIGHT", CHANNEL_VARIETY_BM25, 18.0, 2),
                ChannelHit("LOT-HEAD", CHANNEL_VARIETY_BM25, 14.0, 3),
                ChannelHit("LOT-TAIL-GEM", CHANNEL_VARIETY_BM25, 13.5, 4),
                ChannelHit("LOT-QUOTA-OVER", CHANNEL_VARIETY_BM25, 9.0, 5),
            ),
            CHANNEL_VASE_SEMANTIC: (
                ChannelHit("LOT-HEAD", CHANNEL_VASE_SEMANTIC, 0.90, 1),
                ChannelHit("LOT-TAIL-GEM", CHANNEL_VASE_SEMANTIC, 0.88, 2),
                ChannelHit("LOT-EMBARGO", CHANNEL_VASE_SEMANTIC, 0.85, 3),
                ChannelHit("LOT-FLIGHT", CHANNEL_VASE_SEMANTIC, 0.80, 4),
                ChannelHit("LOT-QUOTA-OVER", CHANNEL_VASE_SEMANTIC, 0.72, 5),
            ),
        },
        eligible_lots=lots,
    )
    return query, bundle


class TestBouquetRecallRanker(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fcr_m6_")
        self.db = ColdChainDatabase(Path(self._tmp.name) / "ranker.sqlite3")
        self.fusion = HybridFlowerFusionService()
        self.embargo = VaseLifeEmbargoService(self.db)
        self.route_gate = FlightRouteGateService(self.db)
        self.quota = PackingQuotaFilterService(
            route_quotas=[
                RouteCargoQuota("YXI", "SHA", 10, 160.0),
                RouteCargoQuota("CAN", "SHA", 10, 160.0),
                RouteCargoQuota("KMG", "SHA", 10, 160.0),
            ]
        )
        self.embargo.publish(
            EmbargoBatchVersion(
                version_id="EMB-M6-1",
                lot_id="LOT-EMBARGO",
                cultivar_code="R1",
                origin_hub="YXI",
                effective_from="2026-12-04T00:00:00Z",
                effective_to="2026-12-05T00:00:00Z",
                measured_vase_hours=34.0,
                decay_grade="BOTRYTIS",
                embargo_reason="灰霉病禁售",
            )
        )
        self.route_gate.upsert_rule(
            FlightSuspensionRule(
                rule_id="FLT-M6-KMG-SHA",
                origin_hub="KMG",
                dest_hub="SHA",
                action=ACTION_SUSPEND,
                priority=100,
                effective_from="2026-12-04T06:00:00Z",
                effective_to="2026-12-04T12:00:00Z",
                reason_code="FOG_SUSPEND",
                reason_detail="昆明停航",
                max_cartons_override=0,
            )
        )
        self.ranker = BouquetRecallRankerService(
            fusion_service=self.fusion,
            route_gate_service=self.route_gate,
            embargo_service=self.embargo,
            quota_service=self.quota,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fulfillment_gates_and_exact_conservation(self) -> None:
        query, bundle = _build_lots_and_bundle()
        res = self.ranker.rank_deliverable_bouquets(query, bundle)
        self.assertEqual(res.recalled_count, 5)
        self.assertEqual(res.deliverable_count, 2)
        self.assertEqual(res.dropped_count, 3)
        self.assertEqual(res.recalled_count, res.deliverable_count + res.dropped_count)

        cats = {d.lot_id: d.drop_category for d in res.dropped_lots}
        self.assertEqual(cats["LOT-EMBARGO"], DROP_CAT_VASE_EMBARGO)
        self.assertEqual(cats["LOT-FLIGHT"], DROP_CAT_FLIGHT_SUSPENDED)
        self.assertEqual(cats["LOT-QUOTA-OVER"], DROP_CAT_PACKING_QUOTA)

    def test_ips_position_debiasing_promotes_high_quality_tail_lot(self) -> None:
        """ IPS debiasing: tail lot with low exposure rank but high CTR overtakes head lot."""
        query, bundle = _build_lots_and_bundle()
        res = self.ranker.rank_deliverable_bouquets(query, bundle)
        self.assertEqual(res.deliverable_offers[0].lot_id, "LOT-TAIL-GEM")
        self.assertGreater(
            res.deliverable_offers[0].ips_boost_factor,
            res.deliverable_offers[1].ips_boost_factor,
        )

    def test_cache_invalidation_on_embargo_and_route_fingerprint_change(self) -> None:
        """cache hits when fingerprints match, and immediately invalidates on embargo or route update."""
        query, bundle = _build_lots_and_bundle()
        r1 = self.ranker.rank_deliverable_bouquets(query, bundle)
        self.assertEqual(r1.cache_status, "MISS_COLD")

        r2 = self.ranker.rank_deliverable_bouquets(query, bundle)
        self.assertEqual(r2.cache_status, "HIT")
        self.assertEqual(r2.cache_key, r1.cache_key)

        # Mutate upstream embargo table -> must invalidate cache and exclude LOT-TAIL-GEM
        self.embargo.publish(
            EmbargoBatchVersion(
                version_id="EMB-M6-2",
                lot_id="LOT-TAIL-GEM",
                cultivar_code="R4",
                origin_hub="CAN",
                effective_from="2026-12-04T06:00:00Z",
                effective_to="2026-12-04T18:00:00Z",
                measured_vase_hours=30.0,
                decay_grade="DECAY",
                embargo_reason="临时衰败禁售",
            )
        )
        r3 = self.ranker.rank_deliverable_bouquets(query, bundle)
        self.assertEqual(r3.cache_status, "MISS_INVALIDATED")
        self.assertIn("embargo_fingerprint_changed", r3.invalidated_reason or "")
        self.assertEqual([o.lot_id for o in r3.deliverable_offers], ["LOT-HEAD"])

        # Mutate upstream flight route rule -> must invalidate cache again
        self.route_gate.upsert_rule(
            FlightSuspensionRule(
                rule_id="FLT-M6-YXI-DELAY",
                origin_hub="YXI",
                dest_hub="SHA",
                action=ACTION_DELAY_CAP,
                priority=60,
                effective_from="2026-12-04T06:00:00Z",
                effective_to="2026-12-04T14:00:00Z",
                reason_code="DELAY",
                reason_detail="玉溪航班延误",
                max_cartons_override=6,
            )
        )
        r4 = self.ranker.rank_deliverable_bouquets(query, bundle)
        self.assertEqual(r4.cache_status, "MISS_INVALIDATED")
        self.assertIn("route_fingerprint_changed", r4.invalidated_reason or "")
        self.assertLess(r4.deliverable_offers[0].delay_factor, 1.0)

    def test_cache_invalidation_on_fusion_hyperparam_change(self) -> None:
        query, bundle = _build_lots_and_bundle()
        self.ranker.rank_deliverable_bouquets(query, bundle)
        r_new = self.ranker.rank_deliverable_bouquets(
            query,
            bundle,
            override_fusion_params=FusionHyperParams(rrf_k=15.0),
        )
        self.assertEqual(r_new.cache_status, "MISS_INVALIDATED")
        self.assertIn("policy_fingerprint_changed", r_new.invalidated_reason or "")

    def test_stage_dag_cycle_detection_rejects_cyclic_graph(self) -> None:
        """ DAG guard: cyclic compute stage dependency raises explicit error with cycle path."""
        self.assertGreaterEqual(len(self.ranker.stage_order), 7)
        with self.assertRaises(ValueError) as ctx:
            self.ranker.verify_stage_dag(
                {
                    "stage_a": ("stage_b",),
                    "stage_b": ("stage_c",),
                    "stage_c": ("stage_a",),
                }
            )
        self.assertIn("stage_a", str(ctx.exception))

    def test_deliverable_posteriors_sum_to_one(self) -> None:
        query, bundle = _build_lots_and_bundle()
        res = self.ranker.rank_deliverable_bouquets(query, bundle)
        self.assertAlmostEqual(
            sum(o.deliverable_posterior for o in res.deliverable_offers),
            1.0,
            places=8,
        )


if __name__ == "__main__":
    unittest.main()
