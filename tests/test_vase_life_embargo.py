"""Unit tests for M4 vase_life_embargo including  and  guards."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from flower_cold_recall.core import ColdChainDatabase
from flower_cold_recall.vase_life_embargo import (
    EmbargoBatchVersion,
    VaseLifeEmbargoService,
)


class TestVaseLifeEmbargo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fcr_m4_")
        self.db_path = Path(self._tmp.name) / "embargo.sqlite3"
        self.db = ColdChainDatabase(self.db_path)
        self.service = VaseLifeEmbargoService(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_overlapping_embargo_version_window_detected_and_blocked(self) -> None:
        """overlapping [effective_from, effective_to) for same lot must be flagged and rejected."""
        v1 = EmbargoBatchVersion(
            version_id="EMB-V1",
            lot_id="LOT-KMG-01",
            cultivar_code="ROSE-CAROLA-A",
            origin_hub="KMG",
            effective_from="2026-12-04T07:00:00Z",
            effective_to="2026-12-04T15:00:00Z",
            measured_vase_hours=40.0,
            decay_grade="ETHYLENE_BURN",
            embargo_reason="预冷乙烯超标",
        )
        res1 = self.service.publish(v1)
        self.assertTrue(res1.accepted)
        self.assertEqual(res1.status, "ACTIVE")

        v2_overlap = EmbargoBatchVersion(
            version_id="EMB-V2-CONFLICT",
            lot_id="LOT-KMG-01",
            cultivar_code="ROSE-CAROLA-A",
            origin_hub="KMG",
            effective_from="2026-12-04T11:00:00Z",
            effective_to="2026-12-04T20:00:00Z",
            measured_vase_hours=43.0,
            decay_grade="CHILL_INJURY",
            embargo_reason="冷害重叠草稿",
        )
        res2 = self.service.publish(v2_overlap)
        self.assertFalse(res2.accepted)
        self.assertEqual(res2.status, "OVERLAP_CONFLICT")
        self.assertEqual(len(res2.conflicts), 1)
        self.assertEqual(res2.conflicts[0].overlap_start, "2026-12-04T11:00:00Z")
        self.assertEqual(res2.conflicts[0].overlap_end, "2026-12-04T15:00:00Z")
        self.assertEqual(len(self.service.list_conflicts()), 1)

    def test_adjacent_half_open_embargo_versions_accepted_cleanly(self) -> None:
        v1 = EmbargoBatchVersion(
            version_id="EMB-ADJ-1",
            lot_id="LOT-KMG-02",
            cultivar_code="ROSE-RED-A",
            origin_hub="KMG",
            effective_from="2026-12-04T00:00:00Z",
            effective_to="2026-12-04T12:00:00Z",
            measured_vase_hours=38.0,
            decay_grade="BOTRYTIS",
            embargo_reason="上午复检禁售",
        )
        v2 = EmbargoBatchVersion(
            version_id="EMB-ADJ-2",
            lot_id="LOT-KMG-02",
            cultivar_code="ROSE-RED-A",
            origin_hub="KMG",
            effective_from="2026-12-04T12:00:00Z",
            effective_to="2026-12-04T24:00:00Z".replace("24:00:00", "23:59:59"),
            measured_vase_hours=41.0,
            decay_grade="BOTRYTIS",
            embargo_reason="下午延续禁售",
        )
        self.assertTrue(self.service.publish(v1).accepted)
        self.assertTrue(self.service.publish(v2).accepted)
        dec_noon = self.service.evaluate_lot("LOT-KMG-02", "2026-12-04T12:00:00Z")
        self.assertTrue(dec_noon.embargoed)
        self.assertEqual(dec_noon.matched_version_id, "EMB-ADJ-2")

    def test_fingerprint_change_listener_notified_on_publish_and_revoke(self) -> None:
        """embargo publish/revoke rotates upstream fingerprint and invokes change listeners."""
        events: list[tuple[str, str]] = []
        self.service.on_fingerprint_change(lambda old_fp, new_fp: events.append((old_fp, new_fp)))

        v1 = EmbargoBatchVersion(
            version_id="EMB-FP-1",
            lot_id="LOT-YXI-05",
            cultivar_code="EUST-A",
            origin_hub="YXI",
            effective_from="2026-12-04T06:00:00Z",
            effective_to="2026-12-04T18:00:00Z",
            measured_vase_hours=35.0,
            decay_grade="PETAL_WILT",
            embargo_reason="花瓣失水",
        )
        res = self.service.publish(v1)
        self.assertTrue(res.fingerprint_changed)
        self.assertEqual(len(events), 1)
        self.assertNotEqual(events[0][0], events[0][1])

        rev = self.service.revoke("EMB-FP-1")
        self.assertTrue(rev["revoked"])
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1][1], events[0][0])

    def test_revoking_version_unblocks_overlapping_replacement(self) -> None:
        v1 = EmbargoBatchVersion(
            version_id="EMB-OLD",
            lot_id="LOT-KMG-06",
            cultivar_code="ROSE-WHITE-B",
            origin_hub="KMG",
            effective_from="2026-12-04T00:00:00Z",
            effective_to="2026-12-05T00:00:00Z",
            measured_vase_hours=32.0,
            decay_grade="BOTRYTIS",
            embargo_reason="初检禁售",
        )
        self.service.publish(v1)
        self.service.revoke("EMB-OLD")

        v2 = EmbargoBatchVersion(
            version_id="EMB-NEW",
            lot_id="LOT-KMG-06",
            cultivar_code="ROSE-WHITE-B",
            origin_hub="KMG",
            effective_from="2026-12-04T04:00:00Z",
            effective_to="2026-12-04T20:00:00Z",
            measured_vase_hours=39.0,
            decay_grade="RECHECK_FAIL",
            embargo_reason="复检缩短窗",
        )
        res = self.service.publish(v2)
        self.assertTrue(res.accepted)

    def test_base_vase_hours_floor_blocks_even_without_embargo_row(self) -> None:
        dec = self.service.evaluate_lot(
            "LOT-CLEAN",
            "2026-12-04T08:00:00Z",
            base_vase_hours=36.0,
            min_vase_hours=48.0,
        )
        self.assertTrue(dec.embargoed)
        self.assertEqual(dec.decay_grade, "VASE_FLOOR_BELOW_MIN")

    def test_wal_persistence_and_snapshot_summary(self) -> None:
        self.service.publish_from_dict(
            {
                "version_id": "EMB-PERSIST",
                "lot_id": "LOT-DLU-03",
                "cultivar_code": "ROSE-DIANA-A",
                "origin_hub": "DLU",
                "effective_from": "2026-12-04T00:00:00Z",
                "effective_to": "2026-12-05T00:00:00Z",
                "measured_vase_hours": 33.0,
                "decay_grade": "STEM_ROT",
                "embargo_reason": "花茎腐烂",
            }
        )
        reopened = VaseLifeEmbargoService(ColdChainDatabase(self.db_path))
        snap = reopened.snapshot_summary()
        self.assertEqual(snap.active_count, 1)
        self.assertIn("LOT-DLU-03", snap.active_lot_ids)
        self.assertEqual(reopened.db_journal_mode if hasattr(reopened, "db_journal_mode") else self.db.journal_mode, "wal")


if __name__ == "__main__":
    unittest.main()
