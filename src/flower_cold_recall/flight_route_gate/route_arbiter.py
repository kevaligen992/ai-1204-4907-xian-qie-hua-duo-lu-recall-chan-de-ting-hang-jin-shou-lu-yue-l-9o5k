"""SQLite WAL air route rule store with explicit priority arbitration and half-open window checks."""

from __future__ import annotations

from typing import Sequence

from ..core.coldchain_db import (
    ColdChainDatabase,
    compute_payload_digest,
    parse_iso_utc_epoch,
    to_iso_utc,
)
from .contracts import (
    ACTION_OPEN,
    ACTION_SEVERITY_ORDER,
    ACTION_SUSPEND,
    FlightRouteDecision,
    FlightSuspensionRule,
    RouteRuleConflict,
)

_FLIGHT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS flight_route_rules (
    rule_id TEXT PRIMARY KEY,
    origin_hub TEXT NOT NULL,
    dest_hub TEXT NOT NULL,
    action TEXT NOT NULL,
    priority INTEGER NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT NOT NULL,
    from_epoch REAL NOT NULL,
    to_epoch REAL NOT NULL,
    reason_code TEXT NOT NULL,
    reason_detail TEXT NOT NULL,
    max_cartons_override INTEGER,
    schedule_version TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_flight_route_pair
    ON flight_route_rules (origin_hub, dest_hub, from_epoch, to_epoch);

CREATE TABLE IF NOT EXISTS flight_schedule_binding (
    binding_key TEXT PRIMARY KEY,
    schedule_version TEXT NOT NULL,
    embargo_fingerprint TEXT NOT NULL
);
"""


def is_in_half_open_window(ts_epoch: float, start_epoch: float, end_epoch: float) -> bool:
    """ guard: exact half-open [start, end) membership so adjacent windows never double-count."""
    return start_epoch <= ts_epoch < end_epoch


def arbitrate_matching_rules(
    origin_hub: str,
    dest_hub: str,
    as_of_ts: str,
    rules: Sequence[FlightSuspensionRule],
    *,
    route_fingerprint: str,
    bound_embargo_fingerprint: str,
) -> FlightRouteDecision:
    """ &  core arbiter: order-invariant rule precedence over [effective_from, effective_to)."""
    as_of_epoch = parse_iso_utc_epoch(as_of_ts)
    as_of_iso = to_iso_utc(as_of_epoch)
    o_hub = origin_hub.upper()
    d_hub = dest_hub.upper()

    matched: list[FlightSuspensionRule] = []
    for rule in rules:
        if rule.origin_hub.upper() != o_hub or rule.dest_hub.upper() != d_hub:
            continue
        start_ep = parse_iso_utc_epoch(rule.effective_from)
        end_ep = parse_iso_utc_epoch(rule.effective_to)
        if is_in_half_open_window(as_of_epoch, start_ep, end_ep):
            matched.append(rule)

    if not matched:
        return FlightRouteDecision(
            origin_hub=o_hub,
            dest_hub=d_hub,
            as_of_ts=as_of_iso,
            action=ACTION_OPEN,
            deliverable=True,
            winning_rule_id=None,
            reason_code="ROUTE_OPEN",
            reason_detail="Cold-chain air freight route operating normally",
            max_cartons_override=None,
            matched_rule_ids=(),
            conflict_report=None,
            route_fingerprint=route_fingerprint,
            bound_embargo_fingerprint=bound_embargo_fingerprint,
        )

    # Explicit deterministic precedence key independent of insertion/input order.
    ranked = sorted(
        matched,
        key=lambda r: (
            -int(r.priority),
            -ACTION_SEVERITY_ORDER.get(r.action, 0),
            r.rule_id,
        ),
    )
    winner = ranked[0]
    shadowed = tuple(r.rule_id for r in ranked[1:])
    conflict_report: RouteRuleConflict | None = None
    if shadowed:
        conflict_report = RouteRuleConflict(
            origin_hub=o_hub,
            dest_hub=d_hub,
            as_of_ts=as_of_iso,
            winning_rule_id=winner.rule_id,
            winning_action=winner.action,
            winning_priority=winner.priority,
            shadowed_rule_ids=shadowed,
            conflict_note=(
                f"Resolved {len(ranked)} concurrent rules by (priority DESC, severity DESC, rule_id ASC): "
                f"{winner.rule_id} [{winner.action}, p={winner.priority}] shadowed {', '.join(shadowed)}"
            ),
        )

    return FlightRouteDecision(
        origin_hub=o_hub,
        dest_hub=d_hub,
        as_of_ts=as_of_iso,
        action=winner.action,
        deliverable=(winner.action != ACTION_SUSPEND),
        winning_rule_id=winner.rule_id,
        reason_code=winner.reason_code,
        reason_detail=winner.reason_detail,
        max_cartons_override=winner.max_cartons_override,
        matched_rule_ids=tuple(r.rule_id for r in ranked),
        conflict_report=conflict_report,
        route_fingerprint=route_fingerprint,
        bound_embargo_fingerprint=bound_embargo_fingerprint,
    )


class FlightRouteRuleStore:
    """SQLite WAL repository for cold-chain flight suspension rules and active schedule binding."""

    def __init__(self, db: ColdChainDatabase) -> None:
        self._db = db
        self._db.execute_script(_FLIGHT_SCHEMA_SQL)

    def bind_schedule(self, schedule_version: str, embargo_fingerprint: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO flight_schedule_binding (binding_key, schedule_version, embargo_fingerprint)
                VALUES ('active', ?, ?)
                ON CONFLICT(binding_key) DO UPDATE SET
                    schedule_version=excluded.schedule_version,
                    embargo_fingerprint=excluded.embargo_fingerprint
                """,
                (schedule_version, embargo_fingerprint),
            )

    def get_binding(self) -> tuple[str, str]:
        row = self._db.fetch_one(
            "SELECT schedule_version, embargo_fingerprint FROM flight_schedule_binding WHERE binding_key='active'"
        )
        if row is None:
            return "unbound", "none"
        return str(row["schedule_version"]), str(row["embargo_fingerprint"])

    def upsert_rules(self, rules: Sequence[FlightSuspensionRule]) -> str:
        with self._db.transaction() as conn:
            for rule in rules:
                start_ep = parse_iso_utc_epoch(rule.effective_from)
                end_ep = parse_iso_utc_epoch(rule.effective_to)
                if start_ep >= end_ep:
                    raise ValueError(
                        f"Rule {rule.rule_id} must satisfy effective_from < effective_to"
                    )
                conn.execute(
                    """
                    INSERT INTO flight_route_rules (
                        rule_id, origin_hub, dest_hub, action, priority,
                        effective_from, effective_to, from_epoch, to_epoch,
                        reason_code, reason_detail, max_cartons_override, schedule_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(rule_id) DO UPDATE SET
                        origin_hub=excluded.origin_hub,
                        dest_hub=excluded.dest_hub,
                        action=excluded.action,
                        priority=excluded.priority,
                        effective_from=excluded.effective_from,
                        effective_to=excluded.effective_to,
                        from_epoch=excluded.from_epoch,
                        to_epoch=excluded.to_epoch,
                        reason_code=excluded.reason_code,
                        reason_detail=excluded.reason_detail,
                        max_cartons_override=excluded.max_cartons_override,
                        schedule_version=excluded.schedule_version
                    """,
                    (
                        rule.rule_id,
                        rule.origin_hub.upper(),
                        rule.dest_hub.upper(),
                        rule.action,
                        int(rule.priority),
                        to_iso_utc(start_ep),
                        to_iso_utc(end_ep),
                        start_ep,
                        end_ep,
                        rule.reason_code,
                        rule.reason_detail,
                        rule.max_cartons_override,
                        rule.schedule_version,
                    ),
                )
        return self.compute_route_fingerprint()

    def clear_rules(self) -> str:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM flight_route_rules")
        return self.compute_route_fingerprint()

    def list_rules(
        self,
        origin_hub: str | None = None,
        dest_hub: str | None = None,
    ) -> list[FlightSuspensionRule]:
        if origin_hub and dest_hub:
            rows = self._db.fetch_all(
                """
                SELECT * FROM flight_route_rules
                WHERE origin_hub = ? AND dest_hub = ?
                ORDER BY priority DESC, rule_id ASC
                """,
                (origin_hub.upper(), dest_hub.upper()),
            )
        else:
            rows = self._db.fetch_all(
                """
                SELECT * FROM flight_route_rules
                ORDER BY origin_hub ASC, dest_hub ASC, priority DESC, rule_id ASC
                """
            )
        return [FlightSuspensionRule.from_dict(r) for r in rows]

    def compute_route_fingerprint(self) -> str:
        schedule_ver, embargo_fp = self.get_binding()
        rows = self._db.fetch_all(
            """
            SELECT rule_id, origin_hub, dest_hub, action, priority,
                   from_epoch, to_epoch, reason_code, max_cartons_override, schedule_version
            FROM flight_route_rules
            ORDER BY rule_id ASC
            """
        )
        return compute_payload_digest(
            {
                "schedule_version": schedule_ver,
                "bound_embargo_fingerprint": embargo_fp,
                "rules": rows,
            }
        )[:20]
