"""Unit tests for M2 hybrid_flower_fusion including  and  guards."""

from __future__ import annotations

from decimal import Decimal, getcontext
import math
import unittest

from flower_cold_recall.floral_query_matcher import (
    CHANNEL_FLORIST_REPURCHASE,
    CHANNEL_VARIETY_BM25,
    CHANNEL_VASE_SEMANTIC,
    ChannelHit,
    MultiChannelRecallBundle,
)
from flower_cold_recall.hybrid_flower_fusion import (
    FusionHyperParams,
    HybridFlowerFusionService,
)


def _sample_bundle() -> MultiChannelRecallBundle:
    return MultiChannelRecallBundle(
        query_id="Q-FUSE-01",
        query_ts="2026-12-04T08:00:00Z",
        channel_hits={
            CHANNEL_VARIETY_BM25: (
                ChannelHit("LOT-1", CHANNEL_VARIETY_BM25, 18.4, 1),
                ChannelHit("LOT-2", CHANNEL_VARIETY_BM25, 12.1, 2),
                ChannelHit("LOT-3", CHANNEL_VARIETY_BM25, 7.5, 3),
                ChannelHit("LOT-4", CHANNEL_VARIETY_BM25, 3.2, 4),
            ),
            CHANNEL_VASE_SEMANTIC: (
                ChannelHit("LOT-2", CHANNEL_VASE_SEMANTIC, 0.96, 1),
                ChannelHit("LOT-3", CHANNEL_VASE_SEMANTIC, 0.89, 2),
                ChannelHit("LOT-1", CHANNEL_VASE_SEMANTIC, 0.72, 3),
                ChannelHit("LOT-5", CHANNEL_VASE_SEMANTIC, 0.65, 4),
            ),
            CHANNEL_FLORIST_REPURCHASE: (
                ChannelHit("LOT-2", CHANNEL_FLORIST_REPURCHASE, 520.0, 1),
                ChannelHit("LOT-1", CHANNEL_FLORIST_REPURCHASE, 310.0, 2),
                ChannelHit("LOT-4", CHANNEL_FLORIST_REPURCHASE, 140.0, 3),
            ),
        },
        eligible_lots={},
    )


class TestHybridFlowerFusion(unittest.TestCase):
    def setUp(self) -> None:
        self.service = HybridFlowerFusionService()

    def test_channel_constant_scaling_invariance_rrf_and_quantile(self) -> None:
        """multiplying one channel raw scores by 1000x must preserve fused ranking and scores."""
        bundle = _sample_bundle()
        report = self.service.verify_scale_invariance(
            bundle,
            target_channel=CHANNEL_VARIETY_BM25,
            scale_factor=1000.0,
        )
        self.assertTrue(report["order_identical"])
        self.assertEqual(report["baseline_order"], report["scaled_order"])
        self.assertLess(report["max_blended_score_delta"], 1e-12)

        report_tiny = self.service.verify_scale_invariance(
            bundle,
            target_channel=CHANNEL_FLORIST_REPURCHASE,
            scale_factor=1e-4,
        )
        self.assertTrue(report_tiny["order_identical"])
        self.assertLess(report_tiny["max_blended_score_delta"], 1e-12)

    def test_extreme_logits_logsumexp_softmax_stability(self) -> None:
        """extreme +/-500 logits must stay finite and match high-precision Decimal oracle."""
        pos_logits = [500.0, 499.0, 496.5, -450.0]
        neg_logits = [-500.0, -501.2, -505.0, -520.0]

        pos_rep = self.service.check_logit_stability(pos_logits, temperature=1.0)
        neg_rep = self.service.check_logit_stability(neg_logits, temperature=1.0)
        self.assertTrue(pos_rep.all_finite)
        self.assertTrue(neg_rep.all_finite)
        self.assertAlmostEqual(pos_rep.prob_sum, 1.0, places=9)
        self.assertAlmostEqual(neg_rep.prob_sum, 1.0, places=9)

        # Compare against 50-digit Decimal shifted reference oracle
        getcontext().prec = 50
        peak = Decimal("500.0")
        oracle_sum = sum((Decimal(str(x)) - peak).exp() for x in pos_logits)
        oracle_lse = float(peak + oracle_sum.ln())
        self.assertLess(abs(pos_rep.logsumexp_value - oracle_lse), 1e-9)

    def test_posterior_probabilities_sum_to_one(self) -> None:
        outcome = self.service.fuse_bundle(_sample_bundle())
        self.assertEqual(len(outcome.candidates), 5)
        prob_total = sum(c.posterior_prob for c in outcome.candidates)
        self.assertAlmostEqual(prob_total, 1.0, places=9)
        self.assertEqual(outcome.candidates[0].fused_rank, 1)

    def test_tied_raw_scores_receive_identical_midrank_quantiles(self) -> None:
        outcome = self.service.fuse_channel_payload(
            query_id="Q-TIE",
            raw_channels={
                CHANNEL_VARIETY_BM25: [
                    {"lot_id": "LOT-B", "raw_score": 10.0},
                    {"lot_id": "LOT-A", "raw_score": 10.0},
                    {"lot_id": "LOT-C", "raw_score": 5.0},
                ]
            },
        )
        by_id = {c.lot_id: c for c in outcome.candidates}
        self.assertAlmostEqual(
            by_id["LOT-A"].channel_quantiles[CHANNEL_VARIETY_BM25],
            by_id["LOT-B"].channel_quantiles[CHANNEL_VARIETY_BM25],
            places=12,
        )
        # Deterministic tie-break puts LOT-A before LOT-B
        self.assertEqual(outcome.candidates[0].lot_id, "LOT-A")

    def test_empty_channel_bundle_returns_empty_outcome(self) -> None:
        empty = MultiChannelRecallBundle(
            query_id="Q-EMPTY",
            query_ts="2026-12-04T08:00:00Z",
            channel_hits={CHANNEL_VARIETY_BM25: ()},
            eligible_lots={},
        )
        outcome = self.service.fuse_bundle(empty)
        self.assertEqual(outcome.candidates, ())
        self.assertEqual(outcome.logsumexp_partition, 0.0)

    def test_non_finite_logit_or_bad_temperature_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.service.logsumexp([1.0, float("nan")], temperature=1.0)
        with self.assertRaises(ValueError):
            self.service.logsumexp([1.0, 2.0], temperature=0.0)
        params = FusionHyperParams(rrf_k=20.0, logit_temperature=0.8)
        outcome = self.service.fuse_bundle(_sample_bundle(), override_params=params)
        self.assertEqual(outcome.params.rrf_k, 20.0)


if __name__ == "__main__":
    unittest.main()
