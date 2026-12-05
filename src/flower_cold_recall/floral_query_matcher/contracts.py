"""Explicit data contracts for M1 fresh-cut flower multi-channel recall."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

CHANNEL_VARIETY_BM25 = "variety_bm25"
CHANNEL_VASE_SEMANTIC = "vase_semantic"
CHANNEL_FLORIST_REPURCHASE = "florist_repurchase"


@dataclass(frozen=True)
class FloralLotProfile:
    lot_id: str
    cultivar_code: str
    cultivar_name: str
    color: str
    grade: str
    origin_hub: str
    harvest_ts: str
    stems_per_bunch: int
    available_stems: int
    weight_kg_per_carton: float
    stems_per_carton: int
    base_vase_hours: float
    semantic_vec: tuple[float, ...]
    tags: tuple[str, ...]
    historical_exposure_rank: int = 1
    historical_ctr: float = 0.1
    # Wall-clock time at which the lot record actually entered the system. Late-arriving
    # backfills carry an ingested_ts later than the sourcing run that should have seen them.
    # Defaults to the event time (harvest_ts) so legacy payloads stay backward compatible.
    ingested_ts: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "FloralLotProfile":
        harvest_ts = str(raw["harvest_ts"])
        return cls(
            lot_id=str(raw["lot_id"]),
            cultivar_code=str(raw["cultivar_code"]),
            cultivar_name=str(raw["cultivar_name"]),
            color=str(raw["color"]),
            grade=str(raw["grade"]),
            origin_hub=str(raw["origin_hub"]),
            harvest_ts=harvest_ts,
            stems_per_bunch=int(raw["stems_per_bunch"]),
            available_stems=int(raw["available_stems"]),
            weight_kg_per_carton=float(raw["weight_kg_per_carton"]),
            stems_per_carton=int(raw["stems_per_carton"]),
            base_vase_hours=float(raw["base_vase_hours"]),
            semantic_vec=tuple(float(v) for v in raw.get("semantic_vec", ())),
            tags=tuple(str(t) for t in raw.get("tags", ())),
            historical_exposure_rank=max(1, int(raw.get("historical_exposure_rank", 1))),
            historical_ctr=float(raw.get("historical_ctr", 0.1)),
            ingested_ts=(
                str(raw["ingested_ts"]) if raw.get("ingested_ts") is not None else harvest_ts
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "cultivar_code": self.cultivar_code,
            "cultivar_name": self.cultivar_name,
            "color": self.color,
            "grade": self.grade,
            "origin_hub": self.origin_hub,
            "harvest_ts": self.harvest_ts,
            "stems_per_bunch": self.stems_per_bunch,
            "available_stems": self.available_stems,
            "weight_kg_per_carton": self.weight_kg_per_carton,
            "stems_per_carton": self.stems_per_carton,
            "base_vase_hours": self.base_vase_hours,
            "semantic_vec": list(self.semantic_vec),
            "tags": list(self.tags),
            "historical_exposure_rank": self.historical_exposure_rank,
            "historical_ctr": self.historical_ctr,
            "ingested_ts": self.ingested_ts if self.ingested_ts is not None else self.harvest_ts,
        }


@dataclass(frozen=True)
class FloristOrderHistory:
    florist_id: str
    lot_id: str
    cultivar_code: str
    stems: int
    order_ts: str
    # Wall-clock ingestion time; a late backfilled order keeps its historical order_ts while
    # recording when it actually arrived. Defaults to order_ts for legacy payloads.
    ingested_ts: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "FloristOrderHistory":
        order_ts = str(raw["order_ts"])
        return cls(
            florist_id=str(raw["florist_id"]),
            lot_id=str(raw["lot_id"]),
            cultivar_code=str(raw["cultivar_code"]),
            stems=int(raw["stems"]),
            order_ts=order_ts,
            ingested_ts=(
                str(raw["ingested_ts"]) if raw.get("ingested_ts") is not None else order_ts
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "florist_id": self.florist_id,
            "lot_id": self.lot_id,
            "cultivar_code": self.cultivar_code,
            "stems": self.stems,
            "order_ts": self.order_ts,
            "ingested_ts": self.ingested_ts if self.ingested_ts is not None else self.order_ts,
        }


@dataclass(frozen=True)
class FloristSearchQuery:
    query_id: str
    florist_id: str
    query_text: str
    preferred_colors: tuple[str, ...]
    dest_hub: str
    requested_stems: int
    min_vase_hours: float
    query_ts: str
    query_vec: tuple[float, ...]
    relevant_lot_ids: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "FloristSearchQuery":
        return cls(
            query_id=str(raw["query_id"]),
            florist_id=str(raw["florist_id"]),
            query_text=str(raw["query_text"]),
            preferred_colors=tuple(str(c) for c in raw.get("preferred_colors", ())),
            dest_hub=str(raw["dest_hub"]),
            requested_stems=int(raw["requested_stems"]),
            min_vase_hours=float(raw.get("min_vase_hours", 48.0)),
            query_ts=str(raw["query_ts"]),
            query_vec=tuple(float(v) for v in raw.get("query_vec", ())),
            relevant_lot_ids=tuple(str(x) for x in raw.get("relevant_lot_ids", ())),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "florist_id": self.florist_id,
            "query_text": self.query_text,
            "preferred_colors": list(self.preferred_colors),
            "dest_hub": self.dest_hub,
            "requested_stems": self.requested_stems,
            "min_vase_hours": self.min_vase_hours,
            "query_ts": self.query_ts,
            "query_vec": list(self.query_vec),
            "relevant_lot_ids": list(self.relevant_lot_ids),
        }


@dataclass(frozen=True)
class ChannelHit:
    lot_id: str
    channel_name: str
    raw_score: float
    channel_rank: int
    matched_terms: tuple[str, ...] = ()
    diagnostic_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "channel_name": self.channel_name,
            "raw_score": round(self.raw_score, 6),
            "channel_rank": self.channel_rank,
            "matched_terms": list(self.matched_terms),
            "diagnostic_note": self.diagnostic_note,
        }


@dataclass(frozen=True)
class MultiChannelRecallBundle:
    query_id: str
    query_ts: str
    channel_hits: dict[str, tuple[ChannelHit, ...]]
    eligible_lots: dict[str, FloralLotProfile]
    excluded_future_lot_ids: tuple[str, ...] = ()
    excluded_future_order_count: int = 0
    idf_snapshot: dict[str, float] = field(default_factory=dict)

    def all_recalled_lot_ids(self) -> list[str]:
        seen: set[str] = set()
        for hits in self.channel_hits.values():
            for hit in hits:
                seen.add(hit.lot_id)
        return sorted(seen)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "query_ts": self.query_ts,
            "recalled_lot_count": len(self.all_recalled_lot_ids()),
            "excluded_future_lot_ids": list(self.excluded_future_lot_ids),
            "excluded_future_order_count": self.excluded_future_order_count,
            "channels": {
                ch: [h.to_dict() for h in hits]
                for ch, hits in self.channel_hits.items()
            },
        }
