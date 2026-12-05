"""Explicit data contracts for M3 cold-chain air freight route suspension arbitration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ACTION_SUSPEND = "SUSPEND"
ACTION_DELAY_CAP = "DELAY_CAP"
ACTION_ALLOW_CHARTER = "ALLOW_CHARTER"
ACTION_OPEN = "OPEN"

ACTION_SEVERITY_ORDER: dict[str, int] = {
    ACTION_SUSPEND: 30,
    ACTION_DELAY_CAP: 20,
    ACTION_ALLOW_CHARTER: 10,
    ACTION_OPEN: 0,
}


@dataclass(frozen=True)
class FlightSuspensionRule:
    rule_id: str
    origin_hub: str
    dest_hub: str
    action: str
    priority: int
    effective_from: str
    effective_to: str
    reason_code: str
    reason_detail: str
    max_cartons_override: int | None = None
    schedule_version: str = "default-schedule"

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        default_schedule_version: str = "default-schedule",
    ) -> "FlightSuspensionRule":
        action = str(raw["action"]).upper()
        if action not in ACTION_SEVERITY_ORDER or action == ACTION_OPEN:
            raise ValueError(f"Unsupported flight rule action: {action}")
        override_val = raw.get("max_cartons_override")
        return cls(
            rule_id=str(raw["rule_id"]),
            origin_hub=str(raw["origin_hub"]).upper(),
            dest_hub=str(raw["dest_hub"]).upper(),
            action=action,
            priority=int(raw["priority"]),
            effective_from=str(raw["effective_from"]),
            effective_to=str(raw["effective_to"]),
            reason_code=str(raw["reason_code"]),
            reason_detail=str(raw.get("reason_detail", "")),
            max_cartons_override=int(override_val) if override_val is not None else None,
            schedule_version=str(raw.get("schedule_version", default_schedule_version)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "origin_hub": self.origin_hub,
            "dest_hub": self.dest_hub,
            "action": self.action,
            "priority": self.priority,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "max_cartons_override": self.max_cartons_override,
            "schedule_version": self.schedule_version,
        }


@dataclass(frozen=True)
class RouteRuleConflict:
    origin_hub: str
    dest_hub: str
    as_of_ts: str
    winning_rule_id: str
    winning_action: str
    winning_priority: int
    shadowed_rule_ids: tuple[str, ...]
    conflict_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_hub": self.origin_hub,
            "dest_hub": self.dest_hub,
            "as_of_ts": self.as_of_ts,
            "winning_rule_id": self.winning_rule_id,
            "winning_action": self.winning_action,
            "winning_priority": self.winning_priority,
            "shadowed_rule_ids": list(self.shadowed_rule_ids),
            "conflict_note": self.conflict_note,
        }


@dataclass(frozen=True)
class FlightRouteDecision:
    origin_hub: str
    dest_hub: str
    as_of_ts: str
    action: str
    deliverable: bool
    winning_rule_id: str | None
    reason_code: str
    reason_detail: str
    max_cartons_override: int | None
    matched_rule_ids: tuple[str, ...]
    conflict_report: RouteRuleConflict | None
    route_fingerprint: str
    bound_embargo_fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_hub": self.origin_hub,
            "dest_hub": self.dest_hub,
            "as_of_ts": self.as_of_ts,
            "action": self.action,
            "deliverable": self.deliverable,
            "winning_rule_id": self.winning_rule_id,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "max_cartons_override": self.max_cartons_override,
            "matched_rule_ids": list(self.matched_rule_ids),
            "conflict_report": (
                self.conflict_report.to_dict() if self.conflict_report is not None else None
            ),
            "route_fingerprint": self.route_fingerprint,
            "bound_embargo_fingerprint": self.bound_embargo_fingerprint,
        }
