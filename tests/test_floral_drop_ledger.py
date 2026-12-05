"""Unit tests for M7 floral_drop_ledger conservation auditing, SQLite WAL, and atomic JSON export."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from flower_cold_recall.bouquet_recall_ranker import (
    DROP_CAT_FLIGHT_SUSPENDED,
    DROP_CAT_PACKING_QUOTA,
    DROP_CAT_VASE_EMBARGO,
    DeliverableBouquetOffer,
    DroppedLotRecord,
    RankedBouquetResult,
)
from flower_cold_recall.core import ColdChainDatabase
from flower_cold_recall.floral_drop_ledger import (
    ConservationAuditError,
    FloralDropLedgerService,
)


def _make_ranked_result(run_id: str = "RUN-001", recalled_override: int | None = None) -> RankedBouquetResult:
    offers = (
        DeliverableBouquetOffer(
            lot_id="LOT-OK-1",
            cultivar_code="ROSE-A",
            cultivar_name="卡布奇诺玫瑰",
            origin_hub="YXI",
            dest_hub="SHA",
            final_rank=1,
            pre_gate_rank=2,
            blended_fusion_score=0.78,
            ips_propensity=0.25,
            ips_boost_factor=1.18,
            route_action="OPEN",
            delay_factor=1.0,
            final_score=0.92,
            deliverable_posterior=1.0,
            required_cartons=2,
            required_weight_kg=28.0,
        ),
    )
    dropped = (
        DroppedLotRecord(
            lot_id="LOT-D1",
            cultivar_code="ROSE-B",
            origin_hub="KMG",
            dest_hub="SHA",
            drop_category=DROP_CAT_VASE_EMBARGO,
            reason_code="BOTRYTIS",
            reason_detail="花期跌破48h",
            pre_gate_fused_score=0.81,
            upstream_ref_id="EMB-V1",
        ),
        DroppedLotRecord(
            lot_id="LOT-D2",
            cultivar_code="ROSE-C",
            origin_hub="KMG",
            dest_hub="SHA",
            drop_category=DROP_CAT_FLIGHT_SUSPENDED,
            reason_code="FOG_STOP",
            reason_detail="昆明停航",
            pre_gate_fused_score=0.75,
            upstream_ref_id="FLT-01",
        ),
        DroppedLotRecord(
            lot_id="LOT-D3",
            cultivar_code="ROSE-D",
            origin_hub="CAN",
            dest_hub="SHA",
            drop_category=DROP_CAT_PACKING_QUOTA,
            reason_code="QUOTA_CARTON_OVERFLOW",
            reason_detail="超箱数配额",
            pre_gate_fused_score=0.62,
            upstream_ref_id="CAN->SHA",
        ),
    )
    recalled = recalled_override if recalled_override is not None else (len(offers) + len(dropped))
    return RankedBouquetResult(
        run_id=run_id,
        query_id="Q-LED-01",
        florist_id="FL-01",
        dest_hub="SHA",
        as_of_ts="2026-12-04T08:30:00Z",
        recalled_count=recalled,
        deliverable_offers=offers,
        dropped_lots=dropped,
        metrics={"status_code": "OK"},
        cache_key="cache-key-001",
        cache_status="MISS_COLD",
        invalidated_reason=None,
        embargo_fingerprint="emb-001",
        route_fingerprint="rte-001",
        policy_fingerprint="pol-001",
    )


class TestFloralDropLedger(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fcr_m7_")
        self.db_path = Path(self._tmp.name) / "ledger.sqlite3"
        self.db = ColdChainDatabase(self.db_path)
        self.service = FloralDropLedgerService(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_record_and_exact_conservation_counts(self) -> None:
        res = _make_ranked_result("RUN-001")
        rec = self.service.record(res)
        self.assertTrue(rec.conservation_verified)
        self.assertEqual(rec.recalled_count, 4)
        self.assertEqual(rec.deliverable_count, 1)
        self.assertEqual(rec.dropped_vase_embargo, 1)
        self.assertEqual(rec.dropped_flight_suspended, 1)
        self.assertEqual(rec.dropped_packing_quota, 1)
        self.assertEqual(rec.dropped_total, 3)

    def test_conservation_violation_raises_audit_error(self) -> None:
        bad = _make_ranked_result("RUN-BAD", recalled_override=9)
        with self.assertRaises(ConservationAuditError):
            self.service.record(bad)

    def test_idempotent_upsert_for_same_run_id(self) -> None:
        res = _make_ranked_result("RUN-IDEM")
        self.service.record(res)
        self.service.record(res)
        self.assertEqual(len(self.service.list_runs()), 1)
        self.assertEqual(len(self.service.list_drop_details("RUN-IDEM")), 3)

    def test_summary_aggregates_multiple_runs_by_category_and_hub(self) -> None:
        self.service.record(_make_ranked_result("RUN-A"))
        self.service.record(_make_ranked_result("RUN-B"))
        summary = self.service.summary()
        self.assertEqual(summary.total_runs, 2)
        self.assertEqual(summary.total_recalled, 8)
        self.assertEqual(summary.total_deliverable, 2)
        self.assertEqual(summary.total_dropped, 6)
        self.assertTrue(summary.all_runs_conserved)
        self.assertEqual(summary.dropped_by_origin_hub["KMG"], 4)
        self.assertEqual(summary.dropped_by_origin_hub["CAN"], 2)

    def test_atomic_json_export_roundtrip_and_digest(self) -> None:
        self.service.record(_make_ranked_result("RUN-EXP"))
        out_path = Path(self._tmp.name) / "exports" / "drop_ledger.json"
        receipt = self.service.export_json(out_path)
        self.assertTrue(out_path.is_file())
        self.assertTrue(receipt.conservation_exact)
        self.assertEqual(receipt.run_count, 1)
        self.assertEqual(receipt.drop_detail_count, 3)

        loaded = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(loaded["ledger_summary"]["total_dropped"], 3)
        self.assertEqual(len(loaded["drop_details"]), 3)

    def test_wal_persistence_across_database_reopen(self) -> None:
        self.service.record(_make_ranked_result("RUN-WAL"))
        reopened = FloralDropLedgerService(ColdChainDatabase(self.db_path))
        summary = reopened.summary()
        self.assertEqual(summary.total_runs, 1)
        self.assertEqual(summary.runs[0].run_id, "RUN-WAL")


if __name__ == "__main__":
    unittest.main()
