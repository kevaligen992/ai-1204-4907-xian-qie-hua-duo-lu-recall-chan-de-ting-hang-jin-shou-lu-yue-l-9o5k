"""Unit tests for M5 packing_quota_filter including  zero-deliverable safe metrics."""

from __future__ import annotations

import unittest

from flower_cold_recall.packing_quota_filter import (
    METRIC_STATUS_EMPTY_GROUND_TRUTH,
    METRIC_STATUS_EMPTY_RECALL_POOL,
    METRIC_STATUS_OK,
    METRIC_STATUS_ZERO_DELIVERABLE,
    PackingCandidateSpec,
    PackingQuotaFilterService,
    RouteCargoQuota,
)


class TestPackingQuotaFilter(unittest.TestCase):
    def setUp(self) -> None:
        self.service = PackingQuotaFilterService(
            route_quotas=[
                RouteCargoQuota("KMG", "SHA", remaining_cartons=5, remaining_weight_kg=65.0),
                RouteCargoQuota("YXI", "SHA", remaining_cartons=10, remaining_weight_kg=140.0),
            ]
        )

    def test_valid_carton_and_weight_candidate_passes(self) -> None:
        spec = PackingCandidateSpec(
            lot_id="LOT-OK",
            origin_hub="YXI",
            dest_hub="SHA",
            available_stems=1200,
            stems_per_carton=200,
            weight_kg_per_carton=13.0,
            requested_stems=400,
        )
        dec = self.service.evaluate_candidate(spec)
        self.assertTrue(dec.passed)
        self.assertEqual(dec.required_cartons, 2)
        self.assertAlmostEqual(dec.required_weight_kg, 26.0)
        self.assertEqual(dec.reason_code, "QUOTA_OK")

    def test_stem_shortage_carton_overflow_and_weight_overflow_reasons(self) -> None:
        stem_short = PackingCandidateSpec("L1", "YXI", "SHA", 300, 200, 12.0, 400)
        carton_over = PackingCandidateSpec("L2", "KMG", "SHA", 2000, 200, 10.0, 1200)
        weight_over = PackingCandidateSpec("L3", "KMG", "SHA", 1000, 200, 16.0, 1000)

        d1 = self.service.evaluate_candidate(stem_short)
        d2 = self.service.evaluate_candidate(carton_over)
        d3 = self.service.evaluate_candidate(weight_over)

        self.assertFalse(d1.passed)
        self.assertEqual(d1.reason_code, "QUOTA_STEM_SHORTAGE")
        self.assertFalse(d2.passed)
        self.assertEqual(d2.reason_code, "QUOTA_CARTON_OVERFLOW")
        self.assertFalse(d3.passed)
        self.assertEqual(d3.reason_code, "QUOTA_WEIGHT_OVERFLOW")

    def test_route_delay_carton_override_tightens_cap(self) -> None:
        spec = PackingCandidateSpec(
            lot_id="LOT-DELAY-CAP",
            origin_hub="YXI",
            dest_hub="SHA",
            available_stems=1200,
            stems_per_carton=200,
            weight_kg_per_carton=12.0,
            requested_stems=800,
            route_max_cartons_override=3,
        )
        dec = self.service.evaluate_candidate(spec)
        self.assertFalse(dec.passed)
        self.assertEqual(dec.effective_carton_cap, 3)
        self.assertEqual(dec.reason_code, "QUOTA_CARTON_OVERFLOW")

    def test_zero_deliverable_and_empty_ground_truth_safe_metrics(self) -> None:
        """zero deliverable candidates or empty relevant ground truth never throw ZeroDivisionError."""
        zero_deliv = self.service.evaluate_metrics(
            deliverable_lot_ids=[],
            relevant_lot_ids=["LOT-1", "LOT-2"],
            recalled_count=4,
            top_k=5,
        )
        self.assertEqual(zero_deliv.status_code, METRIC_STATUS_ZERO_DELIVERABLE)
        self.assertTrue(zero_deliv.empty_query_flag)
        self.assertEqual(zero_deliv.precision_at_k, 0.0)
        self.assertEqual(zero_deliv.recall_at_k, 0.0)
        self.assertEqual(zero_deliv.f1_at_k, 0.0)
        self.assertEqual(zero_deliv.ndcg_at_k, 0.0)

        empty_gt = self.service.evaluate_metrics(
            deliverable_lot_ids=["LOT-1"],
            relevant_lot_ids=[],
            recalled_count=3,
            top_k=5,
        )
        self.assertEqual(empty_gt.status_code, METRIC_STATUS_EMPTY_GROUND_TRUTH)
        self.assertTrue(empty_gt.empty_query_flag)
        self.assertIsNone(empty_gt.ndcg_at_k)
        self.assertIsNone(empty_gt.f1_at_k)

        empty_pool = self.service.evaluate_metrics(
            deliverable_lot_ids=[],
            relevant_lot_ids=["LOT-1"],
            recalled_count=0,
            top_k=5,
        )
        self.assertEqual(empty_pool.status_code, METRIC_STATUS_EMPTY_RECALL_POOL)
        self.assertIsNone(empty_pool.precision_at_k)

    def test_normal_ranking_metrics_match_exact_ndcg(self) -> None:
        m = self.service.evaluate_metrics(
            deliverable_lot_ids=["LOT-1", "LOT-X", "LOT-2"],
            relevant_lot_ids=["LOT-1", "LOT-2"],
            recalled_count=5,
            top_k=3,
        )
        self.assertEqual(m.status_code, METRIC_STATUS_OK)
        self.assertFalse(m.empty_query_flag)
        self.assertAlmostEqual(m.precision_at_k or 0.0, 2.0 / 3.0, places=6)
        self.assertAlmostEqual(m.recall_at_k or 0.0, 1.0, places=6)
        self.assertGreater(m.ndcg_at_k or 0.0, 0.9)

    def test_batch_filter_zero_deliverable_status(self) -> None:
        outcome = self.service.filter_candidates(
            [
                PackingCandidateSpec("L1", "KMG", "SHA", 100, 200, 14.0, 500),
                PackingCandidateSpec("L2", "KMG", "SHA", 2000, 200, 20.0, 1000),
            ]
        )
        self.assertEqual(outcome.status_code, METRIC_STATUS_ZERO_DELIVERABLE)
        self.assertEqual(outcome.passed_lot_ids, ())
        self.assertEqual(len(outcome.dropped_decisions), 2)


if __name__ == "__main__":
    unittest.main()
