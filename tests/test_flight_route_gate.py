"""Unit tests for M3 flight_route_gate including  and  guards."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from flower_cold_recall.core import ColdChainDatabase
from flower_cold_recall.flight_route_gate import (
    ACTION_ALLOW_CHARTER,
    ACTION_DELAY_CAP,
    ACTION_SUSPEND,
    FlightRouteGateService,
    FlightSuspensionRule,
)


class TestFlightRouteGate(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fcr_m3_")
        self.db_path = Path(self._tmp.name) / "routes.sqlite3"
        self.db = ColdChainDatabase(self.db_path)
        self.service = FlightRouteGateService(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_multi_rule_priority_order_invariance_and_conflict_report(self) -> None:
        """shuffling concurrent rule insertion order yields identical winner and conflict trace."""
        rules_payload = [
            {
                "rule_id": "R-CHARTER-LOW",
                "origin_hub": "KMG",
                "dest_hub": "SHA",
                "action": ACTION_ALLOW_CHARTER,
                "priority": 75,
                "effective_from": "2026-12-04T06:00:00Z",
                "effective_to": "2026-12-04T12:00:00Z",
                "reason_code": "CHARTER_REQ",
                "reason_detail": "鲜花包机申请",
            },
            {
                "rule_id": "R-SUSPEND-HIGH",
                "origin_hub": "KMG",
                "dest_hub": "SHA",
                "action": ACTION_SUSPEND,
                "priority": 100,
                "effective_from": "2026-12-04T06:00:00Z",
                "effective_to": "2026-12-04T12:00:00Z",
                "reason_code": "AIRPORT_FOG_STOP",
                "reason_detail": "大雾全线停航",
                "max_cartons_override": 0,
            },
            {
                "rule_id": "R-DELAY-MID",
                "origin_hub": "KMG",
                "dest_hub": "SHA",
                "action": ACTION_DELAY_CAP,
                "priority": 85,
                "effective_from": "2026-12-04T06:00:00Z",
                "effective_to": "2026-12-04T12:00:00Z",
                "reason_code": "DEICE_DELAY",
                "reason_detail": "除冰延误",
                "max_cartons_override": 5,
            },
        ]

        self.service.load_rules(rules_payload, schedule_version="sched-a")
        dec_forward = self.service.evaluate_route("KMG", "SHA", "2026-12-04T09:00:00Z")

        self.service.clear_rules()
        self.service.load_rules(list(reversed(rules_payload)), schedule_version="sched-a")
        dec_reversed = self.service.evaluate_route("KMG", "SHA", "2026-12-04T09:00:00Z")

        self.assertEqual(dec_forward.winning_rule_id, "R-SUSPEND-HIGH")
        self.assertEqual(dec_reversed.winning_rule_id, "R-SUSPEND-HIGH")
        self.assertFalse(dec_forward.deliverable)
        self.assertEqual(dec_forward.matched_rule_ids, dec_reversed.matched_rule_ids)
        self.assertIsNotNone(dec_forward.conflict_report)
        assert dec_forward.conflict_report is not None
        self.assertEqual(
            dec_forward.conflict_report.shadowed_rule_ids,
            ("R-DELAY-MID", "R-CHARTER-LOW"),
        )

    def test_equal_priority_severity_tiebreaker_prefers_suspend(self) -> None:
        self.service.load_rules(
            [
                {
                    "rule_id": "R-A-CHARTER",
                    "origin_hub": "KMG",
                    "dest_hub": "PEK",
                    "action": ACTION_ALLOW_CHARTER,
                    "priority": 90,
                    "effective_from": "2026-12-04T06:00:00Z",
                    "effective_to": "2026-12-04T12:00:00Z",
                    "reason_code": "CHARTER",
                },
                {
                    "rule_id": "R-Z-SUSPEND",
                    "origin_hub": "KMG",
                    "dest_hub": "PEK",
                    "action": ACTION_SUSPEND,
                    "priority": 90,
                    "effective_from": "2026-12-04T06:00:00Z",
                    "effective_to": "2026-12-04T12:00:00Z",
                    "reason_code": "SAFETY_STOP",
                },
            ]
        )
        dec = self.service.evaluate_route("KMG", "PEK", "2026-12-04T07:00:00Z")
        self.assertEqual(dec.action, ACTION_SUSPEND)
        self.assertEqual(dec.winning_rule_id, "R-Z-SUSPEND")

    def test_half_open_window_boundary_exact_partition(self) -> None:
        """adjacent [06:00, 12:00) and [12:00, 18:00) partition 12:00:00Z with zero double-count."""
        self.service.load_rules(
            [
                {
                    "rule_id": "WIN-MORNING",
                    "origin_hub": "KMG",
                    "dest_hub": "SHA",
                    "action": ACTION_SUSPEND,
                    "priority": 100,
                    "effective_from": "2026-12-04T06:00:00Z",
                    "effective_to": "2026-12-04T12:00:00Z",
                    "reason_code": "MORNING_FOG",
                },
                {
                    "rule_id": "WIN-AFTERNOON",
                    "origin_hub": "KMG",
                    "dest_hub": "SHA",
                    "action": ACTION_DELAY_CAP,
                    "priority": 60,
                    "effective_from": "2026-12-04T12:00:00Z",
                    "effective_to": "2026-12-04T18:00:00Z",
                    "reason_code": "AFTERNOON_CAP",
                    "max_cartons_override": 6,
                },
            ]
        )
        audit = self.service.audit_boundary_timestamps(
            "KMG",
            "SHA",
            [
                "2026-12-04T05:59:59Z",
                "2026-12-04T06:00:00Z",
                "2026-12-04T11:59:59Z",
                "2026-12-04T12:00:00Z",
                "2026-12-04T20:00:00+08:00",  # equals 12:00:00Z
                "2026-12-04T18:00:00Z",
            ],
        )
        self.assertEqual(audit["2026-12-04T05:59:59Z"], [])
        self.assertEqual(audit["2026-12-04T06:00:00Z"], ["WIN-MORNING"])
        self.assertEqual(audit["2026-12-04T11:59:59Z"], ["WIN-MORNING"])
        self.assertEqual(audit["2026-12-04T12:00:00Z"], ["WIN-AFTERNOON"])
        self.assertEqual(audit["2026-12-04T20:00:00+08:00"], ["WIN-AFTERNOON"])
        self.assertEqual(audit["2026-12-04T18:00:00Z"], [])

    def test_sqlite_wal_persistence_across_reopen(self) -> None:
        self.service.upsert_rule(
            FlightSuspensionRule(
                rule_id="R-PERSIST-01",
                origin_hub="DLU",
                dest_hub="SHA",
                action=ACTION_SUSPEND,
                priority=95,
                effective_from="2026-12-04T00:00:00Z",
                effective_to="2026-12-04T10:00:00Z",
                reason_code="FROST",
                reason_detail="高原霜冻",
            )
        )
        reopened = FlightRouteGateService(ColdChainDatabase(self.db_path))
        dec = reopened.evaluate_route("DLU", "SHA", "2026-12-04T04:00:00Z")
        self.assertEqual(dec.action, ACTION_SUSPEND)
        self.assertEqual(dec.winning_rule_id, "R-PERSIST-01")

    def test_route_fingerprint_updates_when_embargo_binding_changes(self) -> None:
        fp1 = self.service.sync_embargo_fingerprint("emb-fp-001")
        fp2 = self.service.sync_embargo_fingerprint("emb-fp-002")
        self.assertNotEqual(fp1, fp2)

    def test_invalid_window_or_open_route_behavior(self) -> None:
        with self.assertRaises(ValueError):
            self.service.upsert_rule(
                FlightSuspensionRule(
                    rule_id="R-BAD",
                    origin_hub="KMG",
                    dest_hub="CAN",
                    action=ACTION_SUSPEND,
                    priority=10,
                    effective_from="2026-12-04T12:00:00Z",
                    effective_to="2026-12-04T12:00:00Z",
                    reason_code="BAD",
                    reason_detail="zero length",
                )
            )
        open_dec = self.service.evaluate_route("CAN", "SZX", "2026-12-04T09:00:00Z")
        self.assertTrue(open_dec.deliverable)
        self.assertEqual(open_dec.action, "OPEN")


if __name__ == "__main__":
    unittest.main()
