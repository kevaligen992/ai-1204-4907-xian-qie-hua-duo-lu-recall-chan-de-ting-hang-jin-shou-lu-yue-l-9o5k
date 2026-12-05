"""SQLite WAL persistence for immutable morning-market sourcing versions and their lineage."""

from __future__ import annotations

import json
from typing import Any, Sequence

from ..core.coldchain_db import ColdChainDatabase
from .contracts import (
    VERSION_STATUS_OPEN,
    VERSION_STATUS_SUPERSEDED,
    BackfillFact,
    SourcingVersion,
)

_SOURCING_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS morning_sourcing_versions (
    version_id TEXT PRIMARY KEY,
    lineage_key TEXT NOT NULL,
    query_id TEXT NOT NULL,
    revision_seq INTEGER NOT NULL,
    status TEXT NOT NULL,
    parent_version_id TEXT,
    query_ts TEXT NOT NULL,
    run_ts TEXT NOT NULL,
    run_id TEXT NOT NULL,
    fact_digest TEXT NOT NULL,
    recall_fact_digest TEXT NOT NULL,
    gate_fact_digest TEXT NOT NULL,
    embargo_fingerprint TEXT NOT NULL,
    route_fingerprint TEXT NOT NULL,
    quota_fingerprint TEXT NOT NULL,
    policy_fingerprint TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    recalled_lot_ids TEXT NOT NULL,
    deliverable_lot_ids TEXT NOT NULL,
    dropped_lot_ids TEXT NOT NULL,
    backfill_ref_ids TEXT NOT NULL,
    backfill_count INTEGER NOT NULL,
    adjudication TEXT NOT NULL,
    adjudication_reason TEXT NOT NULL,
    ledger_recorded INTEGER NOT NULL,
    ranked_snapshot TEXT NOT NULL,
    UNIQUE (lineage_key, revision_seq)
);

CREATE INDEX IF NOT EXISTS idx_sourcing_lineage
    ON morning_sourcing_versions (lineage_key, revision_seq);

CREATE TABLE IF NOT EXISTS morning_sourcing_backfills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    event_ts TEXT NOT NULL,
    ingested_ts TEXT NOT NULL,
    detail TEXT NOT NULL,
    FOREIGN KEY (version_id) REFERENCES morning_sourcing_versions(version_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sourcing_backfills_version
    ON morning_sourcing_backfills (version_id);
"""


def _loads_list(raw: str) -> tuple[str, ...]:
    return tuple(json.loads(raw))


class MorningSourcingStore:
    """Stores immutable sourcing versions; only lifecycle status transitions ever mutate rows."""

    def __init__(self, db: ColdChainDatabase) -> None:
        self._db = db
        self._db.execute_script(_SOURCING_SCHEMA_SQL)

    def upsert_version(
        self,
        version: SourcingVersion,
        backfills: Sequence[BackfillFact] = (),
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO morning_sourcing_versions (
                    version_id, lineage_key, query_id, revision_seq, status, parent_version_id,
                    query_ts, run_ts, run_id, fact_digest, recall_fact_digest, gate_fact_digest,
                    embargo_fingerprint, route_fingerprint, quota_fingerprint, policy_fingerprint,
                    cache_key, recalled_lot_ids, deliverable_lot_ids, dropped_lot_ids,
                    backfill_ref_ids, backfill_count, adjudication, adjudication_reason,
                    ledger_recorded, ranked_snapshot
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(version_id) DO UPDATE SET
                    status=excluded.status,
                    cache_key=excluded.cache_key,
                    ledger_recorded=excluded.ledger_recorded
                """,
                (
                    version.version_id,
                    version.lineage_key,
                    version.query_id,
                    version.revision_seq,
                    version.status,
                    version.parent_version_id,
                    version.query_ts,
                    version.run_ts,
                    version.run_id,
                    version.fact_digest,
                    version.recall_fact_digest,
                    version.gate_fact_digest,
                    version.embargo_fingerprint,
                    version.route_fingerprint,
                    version.quota_fingerprint,
                    version.policy_fingerprint,
                    version.cache_key,
                    json.dumps(list(version.recalled_lot_ids), ensure_ascii=False),
                    json.dumps(list(version.deliverable_lot_ids), ensure_ascii=False),
                    json.dumps(list(version.dropped_lot_ids), ensure_ascii=False),
                    json.dumps(list(version.backfill_ref_ids), ensure_ascii=False),
                    version.backfill_count,
                    version.adjudication,
                    version.adjudication_reason,
                    1 if version.ledger_recorded else 0,
                    json.dumps(version.ranked_snapshot, ensure_ascii=False, sort_keys=True),
                ),
            )
            # Replace backfill attribution atomically with the version row.
            conn.execute(
                "DELETE FROM morning_sourcing_backfills WHERE version_id = ?",
                (version.version_id,),
            )
            conn.executemany(
                """
                INSERT INTO morning_sourcing_backfills (
                    version_id, kind, ref_id, event_ts, ingested_ts, detail
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        version.version_id,
                        fact.kind,
                        fact.ref_id,
                        fact.event_ts,
                        fact.ingested_ts,
                        fact.detail,
                    )
                    for fact in backfills
                ],
            )

    def mark_superseded(self, version_id: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                """
                UPDATE morning_sourcing_versions
                SET status = ?
                WHERE version_id = ? AND status = ?
                """,
                (VERSION_STATUS_SUPERSEDED, version_id, VERSION_STATUS_OPEN),
            )

    def mark_finalized(self, version_id: str) -> SourcingVersion | None:
        from .contracts import VERSION_STATUS_FINALIZED

        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE morning_sourcing_versions
                SET status = ?
                WHERE version_id = ? AND status = ?
                """,
                (VERSION_STATUS_FINALIZED, version_id, VERSION_STATUS_OPEN),
            )
            if cur.rowcount == 0:
                return None
        return self.load_version(version_id)

    def load_version(self, version_id: str) -> SourcingVersion | None:
        rows = self._db.fetch_all(
            "SELECT * FROM morning_sourcing_versions WHERE version_id = ?",
            (version_id,),
        )
        return self._row_to_version(rows[0]) if rows else None

    def load_lineage(self, lineage_key: str) -> list[SourcingVersion]:
        rows = self._db.fetch_all(
            """
            SELECT * FROM morning_sourcing_versions
            WHERE lineage_key = ?
            ORDER BY revision_seq ASC
            """,
            (lineage_key,),
        )
        return [self._row_to_version(r) for r in rows]

    def head_version(self, lineage_key: str) -> SourcingVersion | None:
        rows = self._db.fetch_all(
            """
            SELECT * FROM morning_sourcing_versions
            WHERE lineage_key = ?
            ORDER BY revision_seq DESC
            LIMIT 1
            """,
            (lineage_key,),
        )
        return self._row_to_version(rows[0]) if rows else None

    def load_backfills(self, version_id: str) -> list[dict[str, Any]]:
        return self._db.fetch_all(
            """
            SELECT kind, ref_id, event_ts, ingested_ts, detail
            FROM morning_sourcing_backfills
            WHERE version_id = ?
            ORDER BY id ASC
            """,
            (version_id,),
        )

    @staticmethod
    def _row_to_version(row: dict[str, Any]) -> SourcingVersion:
        snapshot = json.loads(str(row["ranked_snapshot"]))
        return SourcingVersion(
            version_id=str(row["version_id"]),
            lineage_key=str(row["lineage_key"]),
            query_id=str(row["query_id"]),
            revision_seq=int(row["revision_seq"]),
            status=str(row["status"]),
            parent_version_id=(
                str(row["parent_version_id"]) if row["parent_version_id"] is not None else None
            ),
            query_ts=str(row["query_ts"]),
            run_ts=str(row["run_ts"]),
            run_id=str(row["run_id"]),
            fact_digest=str(row["fact_digest"]),
            recall_fact_digest=str(row["recall_fact_digest"]),
            gate_fact_digest=str(row["gate_fact_digest"]),
            embargo_fingerprint=str(row["embargo_fingerprint"]),
            route_fingerprint=str(row["route_fingerprint"]),
            quota_fingerprint=str(row["quota_fingerprint"]),
            policy_fingerprint=str(row["policy_fingerprint"]),
            cache_key=str(row["cache_key"]),
            recalled_lot_ids=_loads_list(str(row["recalled_lot_ids"])),
            deliverable_lot_ids=_loads_list(str(row["deliverable_lot_ids"])),
            dropped_lot_ids=_loads_list(str(row["dropped_lot_ids"])),
            backfill_ref_ids=_loads_list(str(row["backfill_ref_ids"])),
            backfill_count=int(row["backfill_count"]),
            adjudication=str(row["adjudication"]),
            adjudication_reason=str(row["adjudication_reason"]),
            ledger_recorded=bool(row["ledger_recorded"]),
            ranked_snapshot=snapshot,
        )
