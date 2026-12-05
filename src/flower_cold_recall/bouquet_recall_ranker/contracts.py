"""Explicit data contracts for M6 fulfillment-aware bouquet recall ranker and cache lineage."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DROP_CAT_VASE_EMBARGO = "VASE_LIFE_EMBARGO"
DROP_CAT_FLIGHT_SUSPENDED = "FLIGHT_ROUTE_SUSPENDED"
DROP_CAT_PACKING_QUOTA = "PACKING_QUOTA_EXCEEDED"


@dataclass(frozen=True)
class PositionDebiasParams:
    ips_eta: float = 0.72
    propensity_floor: float = 0.12
    debias_weight: float = 0.28
    max_boost_ratio: float = 1.85
    delay_penalty_factor: float = 0.82

    @classmethod
    def from_policy(cls, policy: dict[str, Any]) -> "PositionDebiasParams":
        pd = policy.get("position_debias", {})
        ff = policy.get("fulfillment", {})
        return cls(
            ips_eta=float(pd.get("ips_eta", 0.72)),
            propensity_floor=max(0.01, float(pd.get("propensity_floor", 0.12))),
            debias_weight=float(pd.get("debias_weight", 0.28)),
            max_boost_ratio=max(1.0, float(pd.get("max_boost_ratio", 1.85))),
            delay_penalty_factor=max(0.1, min(1.0, float(ff.get("delay_penalty_factor", 0.82)))),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ips_eta": self.ips_eta,
            "propensity_floor": self.propensity_floor,
            "debias_weight": self.debias_weight,
            "max_boost_ratio": self.max_boost_ratio,
            "delay_penalty_factor": self.delay_penalty_factor,
        }


@dataclass(frozen=True)
class DroppedLotRecord:
    lot_id: str
    cultivar_code: str
    origin_hub: str
    dest_hub: str
    drop_category: str
    reason_code: str
    reason_detail: str
    pre_gate_fused_score: float
    upstream_ref_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "cultivar_code": self.cultivar_code,
            "origin_hub": self.origin_hub,
            "dest_hub": self.dest_hub,
            "drop_category": self.drop_category,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "pre_gate_fused_score": round(self.pre_gate_fused_score, 8),
            "upstream_ref_id": self.upstream_ref_id,
        }


@dataclass(frozen=True)
class DeliverableBouquetOffer:
    lot_id: str
    cultivar_code: str
    cultivar_name: str
    origin_hub: str
    dest_hub: str
    final_rank: int
    pre_gate_rank: int
    blended_fusion_score: float
    ips_propensity: float
    ips_boost_factor: float
    route_action: str
    delay_factor: float
    final_score: float
    deliverable_posterior: float
    required_cartons: int
    required_weight_kg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "cultivar_code": self.cultivar_code,
            "cultivar_name": self.cultivar_name,
            "origin_hub": self.origin_hub,
            "dest_hub": self.dest_hub,
            "final_rank": self.final_rank,
            "pre_gate_rank": self.pre_gate_rank,
            "blended_fusion_score": round(self.blended_fusion_score, 8),
            "ips_propensity": round(self.ips_propensity, 6),
            "ips_boost_factor": round(self.ips_boost_factor, 6),
            "route_action": self.route_action,
            "delay_factor": round(self.delay_factor, 4),
            "final_score": round(self.final_score, 8),
            "deliverable_posterior": round(self.deliverable_posterior, 8),
            "required_cartons": self.required_cartons,
            "required_weight_kg": round(self.required_weight_kg, 3),
        }


@dataclass(frozen=True)
class RankedBouquetResult:
    run_id: str
    query_id: str
    florist_id: str
    dest_hub: str
    as_of_ts: str
    recalled_count: int
    deliverable_offers: tuple[DeliverableBouquetOffer, ...]
    dropped_lots: tuple[DroppedLotRecord, ...]
    metrics: dict[str, Any]
    cache_key: str
    cache_status: str
    invalidated_reason: str | None
    embargo_fingerprint: str
    route_fingerprint: str
    policy_fingerprint: str
    route_conflicts: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def deliverable_count(self) -> int:
        return len(self.deliverable_offers)

    @property
    def dropped_count(self) -> int:
        return len(self.dropped_lots)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "query_id": self.query_id,
            "florist_id": self.florist_id,
            "dest_hub": self.dest_hub,
            "as_of_ts": self.as_of_ts,
            "recalled_count": self.recalled_count,
            "deliverable_count": self.deliverable_count,
            "dropped_count": self.dropped_count,
            "conservation_exact": (
                self.recalled_count == self.deliverable_count + self.dropped_count
            ),
            "cache_key": self.cache_key,
            "cache_status": self.cache_status,
            "invalidated_reason": self.invalidated_reason,
            "embargo_fingerprint": self.embargo_fingerprint,
            "route_fingerprint": self.route_fingerprint,
            "policy_fingerprint": self.policy_fingerprint,
            "metrics": dict(self.metrics),
            "route_conflicts": list(self.route_conflicts),
            "deliverable_offers": [o.to_dict() for o in self.deliverable_offers],
            "dropped_lots": [d.to_dict() for d in self.dropped_lots],
        }
