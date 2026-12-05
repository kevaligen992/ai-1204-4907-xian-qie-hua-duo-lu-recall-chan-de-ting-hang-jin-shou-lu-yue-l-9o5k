"""Explicit data contracts for M7 cross-module recall drop attribution and conservation ledger."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class ConservationAuditError(ValueError):
    """Raised when recalled != deliverable + sum(dropped_by_category)."""


@dataclass(frozen=True)
class LedgerRunRecord:
    run_id: str
    query_id: str
    florist_id: str
    dest_hub: str
    as_of_ts: str
    recalled_count: int
    deliverable_count: int
    dropped_total: int
    dropped_vase_embargo: int
    dropped_flight_suspended: int
    dropped_packing_quota: int
    conservation_verified: bool
    cache_status: str
    embargo_fingerprint: str
    route_fingerprint: str
    policy_fingerprint: str
    metric_status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "query_id": self.query_id,
            "florist_id": self.florist_id,
            "dest_hub": self.dest_hub,
            "as_of_ts": self.as_of_ts,
            "recalled_count": self.recalled_count,
            "deliverable_count": self.deliverable_count,
            "dropped_total": self.dropped_total,
            "dropped_vase_embargo": self.dropped_vase_embargo,
            "dropped_flight_suspended": self.dropped_flight_suspended,
            "dropped_packing_quota": self.dropped_packing_quota,
            "conservation_verified": self.conservation_verified,
            "cache_status": self.cache_status,
            "embargo_fingerprint": self.embargo_fingerprint,
            "route_fingerprint": self.route_fingerprint,
            "policy_fingerprint": self.policy_fingerprint,
            "metric_status": self.metric_status,
        }


@dataclass(frozen=True)
class LedgerSummaryReport:
    total_runs: int
    total_recalled: int
    total_deliverable: int
    total_dropped: int
    dropped_by_category: dict[str, int]
    dropped_by_origin_hub: dict[str, int]
    all_runs_conserved: bool
    runs: tuple[LedgerRunRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_runs": self.total_runs,
            "total_recalled": self.total_recalled,
            "total_deliverable": self.total_deliverable,
            "total_dropped": self.total_dropped,
            "conservation_exact": (
                self.total_recalled == self.total_deliverable + self.total_dropped
            ),
            "all_runs_conserved": self.all_runs_conserved,
            "dropped_by_category": dict(sorted(self.dropped_by_category.items())),
            "dropped_by_origin_hub": dict(sorted(self.dropped_by_origin_hub.items())),
            "runs": [r.to_dict() for r in self.runs],
        }


@dataclass(frozen=True)
class LedgerExportReceipt:
    export_path: str
    run_count: int
    drop_detail_count: int
    payload_sha256: str
    conservation_exact: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "export_path": self.export_path,
            "run_count": self.run_count,
            "drop_detail_count": self.drop_detail_count,
            "payload_sha256": self.payload_sha256,
            "conservation_exact": self.conservation_exact,
        }
