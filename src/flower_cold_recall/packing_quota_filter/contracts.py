"""Explicit data contracts for M5 cold-chain carton packing quota filter and safe degradation metrics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

METRIC_STATUS_OK = "OK"
METRIC_STATUS_ZERO_DELIVERABLE = "ZERO_DELIVERABLE"
METRIC_STATUS_EMPTY_GROUND_TRUTH = "EMPTY_GROUND_TRUTH"
METRIC_STATUS_EMPTY_RECALL_POOL = "EMPTY_RECALL_POOL"


@dataclass(frozen=True)
class RouteCargoQuota:
    origin_hub: str
    dest_hub: str
    remaining_cartons: int
    remaining_weight_kg: float

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "RouteCargoQuota":
        return cls(
            origin_hub=str(raw["origin_hub"]).upper(),
            dest_hub=str(raw["dest_hub"]).upper(),
            remaining_cartons=max(0, int(raw["remaining_cartons"])),
            remaining_weight_kg=max(0.0, float(raw["remaining_weight_kg"])),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_hub": self.origin_hub,
            "dest_hub": self.dest_hub,
            "remaining_cartons": self.remaining_cartons,
            "remaining_weight_kg": round(self.remaining_weight_kg, 3),
        }


@dataclass(frozen=True)
class PackingCandidateSpec:
    lot_id: str
    origin_hub: str
    dest_hub: str
    available_stems: int
    stems_per_carton: int
    weight_kg_per_carton: float
    requested_stems: int
    route_max_cartons_override: int | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PackingCandidateSpec":
        override = raw.get("route_max_cartons_override")
        return cls(
            lot_id=str(raw["lot_id"]),
            origin_hub=str(raw["origin_hub"]).upper(),
            dest_hub=str(raw["dest_hub"]).upper(),
            available_stems=int(raw["available_stems"]),
            stems_per_carton=max(1, int(raw["stems_per_carton"])),
            weight_kg_per_carton=float(raw["weight_kg_per_carton"]),
            requested_stems=int(raw["requested_stems"]),
            route_max_cartons_override=int(override) if override is not None else None,
        )


@dataclass(frozen=True)
class PackingQuotaDecision:
    lot_id: str
    origin_hub: str
    dest_hub: str
    passed: bool
    required_cartons: int
    required_weight_kg: float
    effective_carton_cap: int
    remaining_weight_kg: float
    reason_code: str
    reason_detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "origin_hub": self.origin_hub,
            "dest_hub": self.dest_hub,
            "passed": self.passed,
            "required_cartons": self.required_cartons,
            "required_weight_kg": round(self.required_weight_kg, 3),
            "effective_carton_cap": self.effective_carton_cap,
            "remaining_weight_kg": round(self.remaining_weight_kg, 3),
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
        }


@dataclass(frozen=True)
class DegradedQualityMetrics:
    status_code: str
    top_k: int
    recalled_count: int
    deliverable_count: int
    relevant_count: int
    hit_count: int
    precision_at_k: float | None
    recall_at_k: float | None
    f1_at_k: float | None
    ndcg_at_k: float | None
    empty_query_flag: bool
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status_code": self.status_code,
            "top_k": self.top_k,
            "recalled_count": self.recalled_count,
            "deliverable_count": self.deliverable_count,
            "relevant_count": self.relevant_count,
            "hit_count": self.hit_count,
            "precision_at_k": (
                round(self.precision_at_k, 6) if self.precision_at_k is not None else None
            ),
            "recall_at_k": (
                round(self.recall_at_k, 6) if self.recall_at_k is not None else None
            ),
            "f1_at_k": round(self.f1_at_k, 6) if self.f1_at_k is not None else None,
            "ndcg_at_k": round(self.ndcg_at_k, 6) if self.ndcg_at_k is not None else None,
            "empty_query_flag": self.empty_query_flag,
            "note": self.note,
        }


@dataclass(frozen=True)
class PackingFilterOutcome:
    passed_lot_ids: tuple[str, ...]
    dropped_decisions: tuple[PackingQuotaDecision, ...]
    all_decisions: tuple[PackingQuotaDecision, ...]
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status_code": self.status_code,
            "passed_count": len(self.passed_lot_ids),
            "dropped_count": len(self.dropped_decisions),
            "passed_lot_ids": list(self.passed_lot_ids),
            "dropped_decisions": [d.to_dict() for d in self.dropped_decisions],
        }
