"""Tests for M8 versioned morning-market sourcing and late-backfill arbitration.

Covers the audit guarantees required by the sourcing workflow:
  * initial run produces a reviewable OPEN version;
  * re-running an identical fact set is idempotent (no duplicate flower list / ledger rows);
  * late historical backfills revise the OLD order while freezing the prior version;
  * late future-period backfills and FINALIZED orders become NEW-PERIOD results;
  * embargo gate changes revise via a new version bound to one consistent set of facts;
  * recall, gate, ranking and drop attribution always reference the same fact version;
  * versions survive a SQLite WAL database reopen.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from flower_cold_recall.api import FloralRecallRuntime, dispatch
from flower_cold_recall.core import ColdChainDatabase
from flower_cold_recall.floral_drop_ledger import FloralDropLedgerService
from flower_cold_recall.floral_query_matcher import (
    CHANNEL_FLORIST_REPURCHASE,
    FloralLotProfile,
    FloristOrderHistory,
    FloristSearchQuery,
)
from flower_cold_recall.morning_market_sourcing import (
    ADJUDICATION_INITIAL,
    ADJUDICATION_NEW_PERIOD,
    ADJUDICATION_REVISION,
    ADJUDICATION_UNCHANGED,
    VERSION_STATUS_FINALIZED,
    VERSION_STATUS_OPEN,
    VERSION_STATUS_SUPERSEDED,
    MorningMarketSourcingService,
    MorningSourcingStore,
)

QUERY_TS = "2026-12-04T08:30:00Z"
T1 = "2026-12-04T09:00:00Z"
T2 = "2026-12-04T10:00:00Z"
T3 = "2026-12-04T11:00:00Z"


def _lot(lot_id: str, cultivar: str, name: str, color: str, *, ingested: str,
         harvest: str = "2026-12-03T20:00:00Z", vec=(0.9, 0.2, 0.1, 0.85, 0.3, 0.6),
         tags=("红玫瑰", "婚礼", "长花期")) -> FloralLotProfile:
    return FloralLotProfile(
        lot_id=lot_id,
        cultivar_code=cultivar,
        cultivar_name=name,
        color=color,
        grade="A级",
        origin_hub="KMG",
        harvest_ts=harvest,
        stems_per_bunch=20,
        available_stems=1000,
        weight_kg_per_carton=14.0,
        stems_per_carton=200,
        base_vase_hours=144.0,
        semantic_vec=vec,
        tags=tags,
        historical_exposure_rank=2,
        historical_ctr=0.18,
        ingested_ts=ingested,
    )


def _order(lot_id: str, cultivar: str, florist: str, *, order_ts: str, ingested: str,
           stems: int = 300) -> FloristOrderHistory:
    return FloristOrderHistory(
        florist_id=florist,
        lot_id=lot_id,
        cultivar_code=cultivar,
        stems=stems,
        order_ts=order_ts,
        ingested_ts=ingested,
    )


def _query() -> FloristSearchQuery:
    return FloristSearchQuery(
        query_id="Q-M8-001",
        florist_id="FL-M8-01",
        query_text="红玫瑰 婚礼 长花期",
        preferred_colors=("深红", "亮红"),
        dest_hub="SHA",
        requested_stems=400,
        min_vase_hours=72.0,
        query_ts=QUERY_TS,
        query_vec=(0.9, 0.2, 0.1, 0.85, 0.3, 0.6),
    )


class TestMorningMarketSourcing(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fcr_m8_")
        self.db_path = Path(self._tmp.name) / "m8.sqlite3"
        self.runtime = FloralRecallRuntime(db_path=self.db_path, bootstrap_samples=True)
        # Isolated M8 service over the same WAL database / wired M1-M7 services.
        self.store = MorningSourcingStore(ColdChainDatabase(self.db_path))
        self.sourcing = MorningMarketSourcingService(
            db_store=self.store,
            matcher=self.runtime.matcher,
            ranker=self.runtime.ranker,
            ledger=self.runtime.ledger,
        )
        self.base_lots = [
            _lot("LOT-M8-A", "ROSE-CAROLA-A", "卡罗拉红玫瑰", "深红", ingested="2026-12-04T07:30:00Z"),
            _lot("LOT-M8-B", "ROSE-FREE-A", "自由红玫瑰", "亮红", ingested="2026-12-04T07:40:00Z"),
            _lot("LOT-M8-C", "ROSE-CAPPUC-A", "卡布奇诺玫瑰", "焦糖", ingested="2026-12-04T07:50:00Z"),
        ]
        self.base_orders = [
            _order("LOT-M8-A", "ROSE-CAROLA-A", "FL-M8-01",
                   order_ts="2026-12-02T09:00:00Z", ingested="2026-12-02T10:00:00Z"),
        ]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------ initial / idempotent

    def test_initial_run_creates_open_version_and_records_ledger(self) -> None:
        report = self.sourcing.run_sourcing(
            _query(), self.base_lots, self.base_orders, now_ts=T1
        )
        self.assertEqual(report.decision, ADJUDICATION_INITIAL)
        self.assertTrue(report.created_new_version)
        self.assertTrue(report.ledger_recorded)
        version = report.version
        self.assertEqual(version.status, VERSION_STATUS_OPEN)
        self.assertEqual(version.revision_seq, 1)
        self.assertIsNone(version.parent_version_id)
        self.assertTrue(version.ranked_snapshot["conservation_exact"])
        self.assertEqual(len(report.lineage), 1)
        # One deterministic ledger run for this version.
        runs = [r for r in self.runtime.ledger.list_runs() if r.run_id == version.run_id]
        self.assertEqual(len(runs), 1)

    def test_identical_rerun_is_unchanged_and_adds_no_duplicate_ledger(self) -> None:
        first = self.sourcing.run_sourcing(
            _query(), self.base_lots, self.base_orders, now_ts=T1
        )
        ledger_before = len(self.runtime.ledger.list_runs())
        details_before = len(self.runtime.ledger.list_drop_details())

        second = self.sourcing.run_sourcing(
            _query(), self.base_lots, self.base_orders, now_ts=T2
        )
        self.assertEqual(second.decision, ADJUDICATION_UNCHANGED)
        self.assertFalse(second.created_new_version)
        self.assertFalse(second.ledger_recorded)
        # Same frozen version object, identical candidate set and ranking.
        self.assertEqual(second.version.version_id, first.version.version_id)
        self.assertEqual(
            second.version.deliverable_lot_ids, first.version.deliverable_lot_ids
        )
        self.assertEqual(
            second.version.ranked_snapshot["deliverable_offers"],
            first.version.ranked_snapshot["deliverable_offers"],
        )
        # No extra ledger rows / drop details were written.
        self.assertEqual(len(self.runtime.ledger.list_runs()), ledger_before)
        self.assertEqual(len(self.runtime.ledger.list_drop_details()), details_before)
        self.assertEqual(len(self.sourcing.get_lineage(_query())), 1)

    # ------------------------------------------------------- late historical backfill -> revision

    def test_late_historical_backfills_revise_old_order_and_freeze_prior_version(self) -> None:
        first = self.sourcing.run_sourcing(
            _query(), self.base_lots, self.base_orders, now_ts=T1
        )
        old_version = first.version
        old_deliverable = list(old_version.deliverable_lot_ids)
        old_recall_digest = old_version.recall_fact_digest

        # Late-arriving historical lot + repurchase order (ingested after T1, events before query).
        late_lot = _lot(
            "LOT-M8-LATE", "ROSE-MOON-A", "月光红玫瑰", "深红",
            harvest="2026-12-03T22:00:00Z", ingested=T2,
        )
        late_order = _order(
            "LOT-M8-LATE", "ROSE-MOON-A", "FL-M8-01",
            order_ts="2026-12-03T10:00:00Z", ingested="2026-12-04T10:05:00Z",
        )
        aug_lots = self.base_lots + [late_lot]
        aug_orders = self.base_orders + [late_order]

        revision = self.sourcing.run_sourcing(_query(), aug_lots, aug_orders, now_ts=T3)
        self.assertEqual(revision.decision, ADJUDICATION_REVISION)
        self.assertTrue(revision.created_new_version)
        new_version = revision.version
        self.assertEqual(new_version.revision_seq, 2)
        self.assertEqual(new_version.parent_version_id, old_version.version_id)
        self.assertEqual(new_version.status, VERSION_STATUS_OPEN)
        self.assertIn("LOT-M8-LATE", new_version.backfill_ref_ids)
        self.assertEqual(new_version.backfill_count, 2)

        # The old order is frozen, never silently rewritten.
        lineage = {v.version_id: v for v in self.sourcing.get_lineage(_query())}
        frozen = lineage[old_version.version_id]
        self.assertEqual(frozen.status, VERSION_STATUS_SUPERSEDED)
        self.assertEqual(list(frozen.deliverable_lot_ids), old_deliverable)
        self.assertEqual(frozen.recall_fact_digest, old_recall_digest)

        # The revision actually consumes the backfilled facts.
        self.assertNotEqual(new_version.recall_fact_digest, old_recall_digest)
        base_bundle = self.runtime.matcher.recall(_query(), self.base_lots, self.base_orders)
        aug_bundle = self.runtime.matcher.recall(_query(), aug_lots, aug_orders)
        base_rep = {(h.lot_id, round(h.raw_score, 10))
                    for h in base_bundle.channel_hits[CHANNEL_FLORIST_REPURCHASE]}
        aug_rep = {(h.lot_id, round(h.raw_score, 10))
                   for h in aug_bundle.channel_hits[CHANNEL_FLORIST_REPURCHASE]}
        self.assertNotEqual(base_rep, aug_rep)  # historical repurchase score no longer distorted
        self.assertIn("LOT-M8-LATE", aug_bundle.all_recalled_lot_ids())

        # Each version maps to exactly one deterministic ledger run; no duplicate rows.
        run_ids = {r.run_id for r in self.runtime.ledger.list_runs()}
        self.assertIn(old_version.run_id, run_ids)
        self.assertIn(new_version.run_id, run_ids)
        self.assertEqual(
            len([r for r in self.runtime.ledger.list_runs() if r.run_id == new_version.run_id]),
            1,
        )

        # Re-running the revised fact set stays UNCHANGED and writes nothing new.
        ledger_runs = len(self.runtime.ledger.list_runs())
        rerun = self.sourcing.run_sourcing(_query(), aug_lots, aug_orders, now_ts=T3)
        self.assertEqual(rerun.decision, ADJUDICATION_UNCHANGED)
        self.assertEqual(len(self.runtime.ledger.list_runs()), ledger_runs)

    # --------------------------------------------------------- late future backfill -> new period

    def test_late_future_period_backfill_is_new_period_and_keeps_history_frozen(self) -> None:
        first = self.sourcing.run_sourcing(
            _query(), self.base_lots, self.base_orders, now_ts=T1
        )
        # Ingested late, but harvested at/after the query point-in-time: belongs to a new period.
        future_lot = _lot(
            "LOT-M8-FUTURE", "ROSE-NEW-A", "新季红玫瑰", "深红",
            harvest=QUERY_TS,  # harvest == query_ts -> not historically eligible (strict <)
            ingested=T2,
        )
        report = self.sourcing.run_sourcing(
            _query(), self.base_lots + [future_lot], self.base_orders, now_ts=T3
        )
        self.assertEqual(report.decision, ADJUDICATION_NEW_PERIOD)
        self.assertFalse(report.created_new_version)
        self.assertFalse(report.ledger_recorded)
        head = self.sourcing.get_lineage(_query())[-1]
        self.assertEqual(head.version_id, first.version.version_id)
        self.assertEqual(head.status, VERSION_STATUS_OPEN)
        # The future lot is excluded by M1 point-in-time filtering in any case.
        bundle = self.runtime.matcher.recall(
            _query(), self.base_lots + [future_lot], self.base_orders
        )
        self.assertIn("LOT-M8-FUTURE", bundle.excluded_future_lot_ids)

    # ------------------------------------------------------------- finalized order cannot revise

    def test_finalized_order_turns_late_backfill_into_new_period(self) -> None:
        self.sourcing.run_sourcing(_query(), self.base_lots, self.base_orders, now_ts=T1)
        sealed = self.sourcing.finalize_order(_query())
        self.assertIsNotNone(sealed)
        self.assertEqual(sealed.status, VERSION_STATUS_FINALIZED)

        late_lot = _lot(
            "LOT-M8-LATE2", "ROSE-MOON-B", "月影红玫瑰", "深红",
            harvest="2026-12-03T22:30:00Z", ingested=T2,
        )
        report = self.sourcing.run_sourcing(
            _query(), self.base_lots + [late_lot], self.base_orders, now_ts=T3
        )
        self.assertEqual(report.decision, ADJUDICATION_NEW_PERIOD)
        self.assertFalse(report.created_new_version)
        head = self.sourcing.get_lineage(_query())[-1]
        self.assertEqual(head.status, VERSION_STATUS_FINALIZED)
        self.assertNotIn("LOT-M8-LATE2", head.deliverable_lot_ids)

    # ----------------------------------------------- gate (embargo) change revises on same facts

    def test_embargo_gate_change_revises_with_one_consistent_fact_version(self) -> None:
        q = self.runtime.sample_queries[0]
        first = self.runtime.execute_versioned_sourcing(
            q, record_ledger=True, now_ts=T1
        )
        self.assertEqual(first["decision"], ADJUDICATION_INITIAL)
        old_fp = first["version"]["embargo_fingerprint"]
        target_lot = "LOT-YXI-261204-09"
        self.assertIn(target_lot, first["version"]["deliverable_lot_ids"])

        # Publish an embargo covering the query window for the target lot.
        status, pub = dispatch(
            "POST",
            "/api/embargo/publish",
            {
                "version_id": "EMB-M8-REV-01",
                "lot_id": target_lot,
                "cultivar_code": "ROSE-CAPPUC-A",
                "origin_hub": "YXI",
                "effective_from": "2026-12-04T06:00:00Z",
                "effective_to": "2026-12-04T18:00:00Z",
                "measured_vase_hours": 33.0,
                "decay_grade": "COLD_BREAK",
                "embargo_reason": "M8修订场景：玉溪冷链断温禁售",
            },
            runtime=self.runtime,
        )
        self.assertEqual(status, 200)
        self.assertTrue(pub["accepted"])

        second = self.runtime.execute_versioned_sourcing(
            q, record_ledger=True, now_ts=T2
        )
        self.assertEqual(second["decision"], ADJUDICATION_REVISION)
        new_version = second["version"]
        self.assertEqual(new_version["revision_seq"], 2)
        self.assertNotEqual(new_version["embargo_fingerprint"], old_fp)
        self.assertEqual(
            new_version["embargo_fingerprint"], self.runtime.embargo.active_fingerprint()
        )
        # Recall facts unchanged; only the gate fact version moved.
        self.assertEqual(
            new_version["recall_fact_digest"], first["version"]["recall_fact_digest"]
        )
        self.assertNotEqual(
            new_version["gate_fact_digest"], first["version"]["gate_fact_digest"]
        )

        # Same fact version across recall -> gate -> ranking -> drop attribution.
        ranked = new_version["ranked_snapshot"]
        self.assertTrue(ranked["conservation_exact"])
        self.assertNotIn(target_lot, new_version["deliverable_lot_ids"])
        self.assertIn(target_lot, new_version["dropped_lot_ids"])
        drop = next(d for d in ranked["dropped_lots"] if d["lot_id"] == target_lot)
        self.assertEqual(drop["upstream_ref_id"], "EMB-M8-REV-01")
        self.assertEqual(ranked["embargo_fingerprint"], new_version["embargo_fingerprint"])

        # Old version remains frozen and still shows the lot as deliverable.
        lineage = self.runtime.sourcing.get_lineage(q)
        self.assertEqual(lineage[0].status, VERSION_STATUS_SUPERSEDED)
        self.assertIn(target_lot, lineage[0].deliverable_lot_ids)

        # Two distinct ledger runs, each recorded exactly once; totals still conserve.
        summary = self.runtime.ledger.summary()
        self.assertTrue(summary.all_runs_conserved)
        run_ids = [r.run_id for r in summary.runs]
        self.assertEqual(len(run_ids), len(set(run_ids)))

    # ------------------------------------------------- distinct point-in-time starts fresh lineage

    def test_new_period_query_starts_own_lineage_and_consumes_backfill_there(self) -> None:
        self.sourcing.run_sourcing(_query(), self.base_lots, self.base_orders, now_ts=T1)

        # A later sourcing period (new query_ts) is a different order lineage, not a revision.
        next_query = FloristSearchQuery(
            query_id="Q-M8-001",
            florist_id="FL-M8-01",
            query_text="红玫瑰 婚礼 长花期",
            preferred_colors=("深红", "亮红"),
            dest_hub="SHA",
            requested_stems=400,
            min_vase_hours=72.0,
            query_ts="2026-12-05T08:30:00Z",
            query_vec=(0.9, 0.2, 0.1, 0.85, 0.3, 0.6),
        )
        next_report = self.sourcing.run_sourcing(
            next_query, self.base_lots, self.base_orders, now_ts="2026-12-05T09:00:00Z"
        )
        self.assertEqual(next_report.decision, ADJUDICATION_INITIAL)
        self.assertEqual(next_report.version.revision_seq, 1)
        self.assertNotEqual(
            next_report.version.lineage_key, self.sourcing.get_lineage(_query())[0].lineage_key
        )
        # The historical order is untouched and still has exactly one version.
        self.assertEqual(len(self.sourcing.get_lineage(_query())), 1)

    # ----------------------------------------------------------------------- WAL re-open persistence

    def test_version_lineage_persists_across_database_reopen(self) -> None:
        self.sourcing.run_sourcing(_query(), self.base_lots, self.base_orders, now_ts=T1)
        late_lot = _lot(
            "LOT-M8-REOPEN", "ROSE-MOON-C", "月华红玫瑰", "深红",
            harvest="2026-12-03T23:00:00Z", ingested=T2,
        )
        self.sourcing.run_sourcing(
            _query(), self.base_lots + [late_lot], self.base_orders, now_ts=T3
        )

        reopened = FloralRecallRuntime(db_path=self.db_path, bootstrap_samples=False)
        lineage = reopened.sourcing.get_lineage(_query())
        self.assertEqual([v.revision_seq for v in lineage], [1, 2])
        self.assertEqual(lineage[0].status, VERSION_STATUS_SUPERSEDED)
        self.assertEqual(lineage[1].status, VERSION_STATUS_OPEN)
        self.assertIn("LOT-M8-REOPEN", lineage[1].backfill_ref_ids)
        backfills = reopened.sourcing_store.load_backfills(lineage[1].version_id)
        self.assertTrue(any(b["ref_id"] == "LOT-M8-REOPEN" for b in backfills))
        # Ledger remains independently readable and conserved after reopen.
        self.assertTrue(FloralDropLedgerService(reopened.db).summary().all_runs_conserved)


if __name__ == "__main__":
    unittest.main()
