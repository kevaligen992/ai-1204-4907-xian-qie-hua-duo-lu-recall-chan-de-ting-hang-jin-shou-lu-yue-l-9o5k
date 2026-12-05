"""Public service facade for M3 flight_route_gate."""

from __future__ import annotations

from typing import Any, Sequence

from ..core.coldchain_db import ColdChainDatabase, parse_iso_utc_epoch
from ..vase_life_embargo.contracts import EmbargoSnapshotSummary
from .contracts import FlightRouteDecision, FlightSuspensionRule
from .route_arbiter import (
    FlightRouteRuleStore,
    arbitrate_matching_rules,
    is_in_half_open_window,
)


class FlightRouteGateService:
    """Enforces origin-to-destination cold-chain air freight suspension and delay rules."""

    def __init__(self, db: ColdChainDatabase) -> None:
        self._store = FlightRouteRuleStore(db)

    def bind_embargo_snapshot(
        self,
        schedule_version: str,
        embargo_snapshot: EmbargoSnapshotSummary,
    ) -> str:
        self._store.bind_schedule(
            schedule_version=schedule_version,
            embargo_fingerprint=embargo_snapshot.embargo_fingerprint,
        )
        return self._store.compute_route_fingerprint()

    def sync_embargo_fingerprint(self, embargo_fingerprint: str) -> str:
        schedule_ver, _ = self._store.get_binding()
        self._store.bind_schedule(
            schedule_version=schedule_ver,
            embargo_fingerprint=embargo_fingerprint,
        )
        return self._store.compute_route_fingerprint()

    def load_rules(
        self,
        rules_payload: Sequence[dict[str, Any]],
        schedule_version: str = "default-schedule",
        embargo_fingerprint: str | None = None,
    ) -> str:
        rules = [
            FlightSuspensionRule.from_dict(item, default_schedule_version=schedule_version)
            for item in rules_payload
        ]
        _, current_embargo = self._store.get_binding()
        self._store.bind_schedule(
            schedule_version=schedule_version,
            embargo_fingerprint=(
                embargo_fingerprint if embargo_fingerprint is not None else current_embargo
            ),
        )
        return self._store.upsert_rules(rules)

    def upsert_rule(self, rule: FlightSuspensionRule) -> str:
        return self._store.upsert_rules([rule])

    def evaluate_route(
        self,
        origin_hub: str,
        dest_hub: str,
        as_of_ts: str,
    ) -> FlightRouteDecision:
        rules = self._store.list_rules(origin_hub=origin_hub, dest_hub=dest_hub)
        _, bound_embargo_fp = self._store.get_binding()
        route_fp = self._store.compute_route_fingerprint()
        return arbitrate_matching_rules(
            origin_hub=origin_hub,
            dest_hub=dest_hub,
            as_of_ts=as_of_ts,
            rules=rules,
            route_fingerprint=route_fp,
            bound_embargo_fingerprint=bound_embargo_fp,
        )

    def audit_boundary_timestamps(
        self,
        origin_hub: str,
        dest_hub: str,
        timestamps: Sequence[str],
    ) -> dict[str, list[str]]:
        """Return exact matching rule IDs for each probe timestamp under [start, end) semantics."""
        rules = self._store.list_rules(origin_hub=origin_hub, dest_hub=dest_hub)
        result: dict[str, list[str]] = {}
        for ts in timestamps:
            ts_ep = parse_iso_utc_epoch(ts)
            hits = [
                r.rule_id
                for r in rules
                if is_in_half_open_window(
                    ts_ep,
                    parse_iso_utc_epoch(r.effective_from),
                    parse_iso_utc_epoch(r.effective_to),
                )
            ]
            result[ts] = sorted(hits)
        return result

    def list_rules(
        self,
        origin_hub: str | None = None,
        dest_hub: str | None = None,
    ) -> list[FlightSuspensionRule]:
        return self._store.list_rules(origin_hub=origin_hub, dest_hub=dest_hub)

    def active_fingerprint(self) -> str:
        return self._store.compute_route_fingerprint()

    def clear_rules(self) -> str:
        return self._store.clear_rules()
