"""Explicit data contracts for M8 morning-market sourcing versioning and late-backfill arbitration.

A *sourcing version* freezes one point-in-time 查花 (floral sourcing) run together with the
exact fact set that produced it: the recall pool visible at run time, the active embargo /
flight / quota / policy gate fingerprints, the resulting ranked flower list and its drop
ledger. Late-arriving backfills never mutate a frozen version; they are explicitly adjudicated
as either a *revision* of the old order or a *new-period* result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# --- Sourcing version lifecycle -----------------------------------------------------------

# Open: later eligible backfills / gate changes may produce a revision of this order.
VERSION_STATUS_OPEN = "OPEN"
# Superseded: a revised version now represents this order; the record itself stays immutable.
VERSION_STATUS_SUPERSEDED = "SUPERSEDED"
# Finalized: sealed by the operator; no further backfill may amend it (becomes a new period).
VERSION_STATUS_FINALIZED = "FINALIZED"

# --- Adjudication outcomes for a late-arriving fact ---------------------------------------

# First run of the order; no prior sourcing version exists yet.
ADJUDICATION_INITIAL = "INITIAL"
# Re-run against an identical fact set: return the stored version, do not add ledger rows.
ADJUDICATION_UNCHANGED = "UNCHANGED"
# Historical fact that arrived after the old run; order still open -> revise the old order.
ADJUDICATION_REVISION = "REVISION_OLD_ORDER"
# Fact belongs to a later period, or the old order is finalized -> a new-period result.
ADJUDICATION_NEW_PERIOD = "NEW_PERIOD"

BACKFILL_KIND_LOT = "LOT"
BACKFILL_KIND_ORDER = "REPURCHASE_ORDER"


@dataclass(frozen=True)
class BackfillFact:
    """One late-arriving catalog lot or repurchase order detected at run time."""

    kind: str
    ref_id: str
    event_ts: str
    ingested_ts: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "ref_id": self.ref_id,
            "event_ts": self.event_ts,
            "ingested_ts": self.ingested_ts,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class SourcingVersion:
    """An immutable, re-verifiable snapshot of one morning-market sourcing run."""

    version_id: str
    lineage_key: str
    query_id: str
    revision_seq: int
    status: str
    parent_version_id: str | None
    query_ts: str
    run_ts: str
    # Deterministic M6 run id so re-running the same version upserts one ledger row, never two.
    run_id: str
    fact_digest: str
    recall_fact_digest: str
    gate_fact_digest: str
    embargo_fingerprint: str
    route_fingerprint: str
    quota_fingerprint: str
    policy_fingerprint: str
    cache_key: str
    recalled_lot_ids: tuple[str, ...]
    deliverable_lot_ids: tuple[str, ...]
    dropped_lot_ids: tuple[str, ...]
    backfill_ref_ids: tuple[str, ...]
    backfill_count: int
    adjudication: str
    adjudication_reason: str
    ledger_recorded: bool
    ranked_snapshot: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "lineage_key": self.lineage_key,
            "query_id": self.query_id,
            "revision_seq": self.revision_seq,
            "status": self.status,
            "parent_version_id": self.parent_version_id,
            "query_ts": self.query_ts,
            "run_ts": self.run_ts,
            "run_id": self.run_id,
            "fact_digest": self.fact_digest,
            "recall_fact_digest": self.recall_fact_digest,
            "gate_fact_digest": self.gate_fact_digest,
            "embargo_fingerprint": self.embargo_fingerprint,
            "route_fingerprint": self.route_fingerprint,
            "quota_fingerprint": self.quota_fingerprint,
            "policy_fingerprint": self.policy_fingerprint,
            "cache_key": self.cache_key,
            "recalled_lot_ids": list(self.recalled_lot_ids),
            "deliverable_lot_ids": list(self.deliverable_lot_ids),
            "dropped_lot_ids": list(self.dropped_lot_ids),
            "backfill_ref_ids": list(self.backfill_ref_ids),
            "backfill_count": self.backfill_count,
            "adjudication": self.adjudication,
            "adjudication_reason": self.adjudication_reason,
            "ledger_recorded": self.ledger_recorded,
            "ranked_snapshot": dict(self.ranked_snapshot),
        }


@dataclass(frozen=True)
class SourcingRunReport:
    """Result returned to callers: the selected version plus a fully auditable lineage trail."""

    version: SourcingVersion
    lineage: tuple[SourcingVersion, ...]
    backfills: tuple[BackfillFact, ...]
    created_new_version: bool
    ledger_recorded: bool
    ledger_run_id: str | None
    decision: str
    decision_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "decision_reason": self.decision_reason,
            "created_new_version": self.created_new_version,
            "ledger_recorded": self.ledger_recorded,
            "ledger_run_id": self.ledger_run_id,
            "backfills": [b.to_dict() for b in self.backfills],
            "version": self.version.to_dict(),
            # Lineage entries are summary-level; the full flower list lives on the head version.
            "lineage": [_summary(v) for v in self.lineage],
        }


def _summary(version: SourcingVersion) -> dict[str, Any]:
    payload = version.to_dict()
    payload.pop("ranked_snapshot", None)
    return payload
