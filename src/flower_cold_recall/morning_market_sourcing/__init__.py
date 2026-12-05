"""M8 morning_market_sourcing public facade.

Versioned, re-verifiable morning-market 查花 (sourcing) and 折损台账 (drop-ledger) entry with
explicit late-backfill arbitration (old-order revision vs new-period result) and idempotent
re-runs bound to one immutable version of recall + gate facts.
"""

from __future__ import annotations

from .contracts import (
    ADJUDICATION_INITIAL,
    ADJUDICATION_NEW_PERIOD,
    ADJUDICATION_REVISION,
    ADJUDICATION_UNCHANGED,
    BACKFILL_KIND_LOT,
    BACKFILL_KIND_ORDER,
    VERSION_STATUS_FINALIZED,
    VERSION_STATUS_OPEN,
    VERSION_STATUS_SUPERSEDED,
    BackfillFact,
    SourcingRunReport,
    SourcingVersion,
)
from .service import MorningMarketSourcingService, build_lineage_key
from .version_store import MorningSourcingStore

__all__ = [
    "ADJUDICATION_INITIAL",
    "ADJUDICATION_NEW_PERIOD",
    "ADJUDICATION_REVISION",
    "ADJUDICATION_UNCHANGED",
    "BACKFILL_KIND_LOT",
    "BACKFILL_KIND_ORDER",
    "VERSION_STATUS_FINALIZED",
    "VERSION_STATUS_OPEN",
    "VERSION_STATUS_SUPERSEDED",
    "BackfillFact",
    "MorningMarketSourcingService",
    "MorningSourcingStore",
    "SourcingRunReport",
    "SourcingVersion",
    "build_lineage_key",
]
