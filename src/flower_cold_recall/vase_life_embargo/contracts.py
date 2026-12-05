"""Explicit data contracts for M4 post-harvest vase-life decay embargo registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STATUS_ACTIVE = "ACTIVE"
STATUS_REVOKED = "REVOKED"
STATUS_OVERLAP_CONFLICT = "OVERLAP_CONFLICT"
INTERVAL_CONVENTION = "HALF_OPEN_[effective_from,effective_to)"


@dataclass(frozen=True)
class EmbargoBatchVersion:
    version_id: str
    lot_id: str
    cultivar_code: str
    origin_hub: str
    effective_from: str
    effective_to: str
    measured_vase_hours: float
    decay_grade: str
    embargo_reason: str
    published_by: str = "qc-system"
    status: str = STATUS_ACTIVE
    interval_mode: str = INTERVAL_CONVENTION

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "EmbargoBatchVersion":
        return cls(
            version_id=str(raw["version_id"]),
            lot_id=str(raw["lot_id"]),
            cultivar_code=str(raw["cultivar_code"]),
            origin_hub=str(raw["origin_hub"]),
            effective_from=str(raw["effective_from"]),
            effective_to=str(raw["effective_to"]),
            measured_vase_hours=float(raw["measured_vase_hours"]),
            decay_grade=str(raw["decay_grade"]),
            embargo_reason=str(raw["embargo_reason"]),
            published_by=str(raw.get("published_by", "qc-system")),
            status=str(raw.get("status", STATUS_ACTIVE)),
            interval_mode=str(raw.get("interval_mode", INTERVAL_CONVENTION)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "lot_id": self.lot_id,
            "cultivar_code": self.cultivar_code,
            "origin_hub": self.origin_hub,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "measured_vase_hours": self.measured_vase_hours,
            "decay_grade": self.decay_grade,
            "embargo_reason": self.embargo_reason,
            "published_by": self.published_by,
            "status": self.status,
            "interval_mode": self.interval_mode,
        }


@dataclass(frozen=True)
class EmbargoOverlapConflict:
    candidate_version_id: str
    existing_version_id: str
    lot_id: str
    overlap_start: str
    overlap_end: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_version_id": self.candidate_version_id,
            "existing_version_id": self.existing_version_id,
            "lot_id": self.lot_id,
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class EmbargoPublishResult:
    accepted: bool
    status: str
    version_id: str
    embargo_fingerprint: str
    fingerprint_changed: bool
    conflicts: tuple[EmbargoOverlapConflict, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "status": self.status,
            "version_id": self.version_id,
            "embargo_fingerprint": self.embargo_fingerprint,
            "fingerprint_changed": self.fingerprint_changed,
            "conflicts": [c.to_dict() for c in self.conflicts],
        }


@dataclass(frozen=True)
class EmbargoLookupDecision:
    lot_id: str
    as_of_ts: str
    embargoed: bool
    matched_version_id: str | None
    decay_grade: str | None
    measured_vase_hours: float | None
    reason: str
    embargo_fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "as_of_ts": self.as_of_ts,
            "embargoed": self.embargoed,
            "matched_version_id": self.matched_version_id,
            "decay_grade": self.decay_grade,
            "measured_vase_hours": self.measured_vase_hours,
            "reason": self.reason,
            "embargo_fingerprint": self.embargo_fingerprint,
        }


@dataclass(frozen=True)
class EmbargoSnapshotSummary:
    embargo_fingerprint: str
    active_count: int
    conflict_count: int
    active_lot_ids: tuple[str, ...]
    active_version_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "embargo_fingerprint": self.embargo_fingerprint,
            "active_count": self.active_count,
            "conflict_count": self.conflict_count,
            "active_lot_ids": list(self.active_lot_ids),
            "active_version_ids": list(self.active_version_ids),
        }
