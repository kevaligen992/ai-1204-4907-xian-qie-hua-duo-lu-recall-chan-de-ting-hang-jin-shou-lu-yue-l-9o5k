"""SQLite WAL persistence engine for vase-life embargo versions, overlap blocking, and fingerprints."""

from __future__ import annotations

from typing import Callable

from ..core.coldchain_db import (
    ColdChainDatabase,
    compute_payload_digest,
    parse_iso_utc_epoch,
    to_iso_utc,
)
from .contracts import (
    INTERVAL_CONVENTION,
    STATUS_ACTIVE,
    STATUS_OVERLAP_CONFLICT,
    STATUS_REVOKED,
    EmbargoBatchVersion,
    EmbargoLookupDecision,
    EmbargoOverlapConflict,
    EmbargoPublishResult,
    EmbargoSnapshotSummary,
)

_EMBARGO_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS vase_embargo_versions (
    version_id TEXT PRIMARY KEY,
    lot_id TEXT NOT NULL,
    cultivar_code TEXT NOT NULL,
    origin_hub TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT NOT NULL,
    from_epoch REAL NOT NULL,
    to_epoch REAL NOT NULL,
    measured_vase_hours REAL NOT NULL,
    decay_grade TEXT NOT NULL,
    embargo_reason TEXT NOT NULL,
    published_by TEXT NOT NULL,
    status TEXT NOT NULL,
    interval_mode TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_embargo_lot_status
    ON vase_embargo_versions (lot_id, status, from_epoch, to_epoch);

CREATE TABLE IF NOT EXISTS vase_embargo_conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_version_id TEXT NOT NULL,
    existing_version_id TEXT NOT NULL,
    lot_id TEXT NOT NULL,
    overlap_start TEXT NOT NULL,
    overlap_end TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""


def half_open_overlap(
    start_a: float,
    end_a: float,
    start_b: float,
    end_b: float,
) -> tuple[float, float] | None:
    """Return overlapping half-open sub-interval [max(s), min(e)) or None if disjoint/adjacent."""
    low = max(start_a, start_b)
    high = min(end_a, end_b)
    if low < high:
        return low, high
    return None


class VaseLifeEmbargoStore:
    """Manages versioned vase-life decay embargoes with  overlap guard and  fingerprints."""

    def __init__(self, db: ColdChainDatabase) -> None:
        self._db = db
        self._db.execute_script(_EMBARGO_SCHEMA_SQL)
        self._listeners: list[Callable[[str, str], None]] = []

    def register_fingerprint_listener(
        self,
        callback: Callable[[str, str], None],
    ) -> None:
        self._listeners.append(callback)

    def _notify_listeners(self, old_fp: str, new_fp: str) -> None:
        if old_fp == new_fp:
            return
        for callback in self._listeners:
            callback(old_fp, new_fp)

    def compute_active_fingerprint(self) -> str:
        """ upstream digest: deterministic SHA-256 over all ACTIVE embargo versions."""
        rows = self._db.fetch_all(
            """
            SELECT version_id, lot_id, cultivar_code, origin_hub,
                   from_epoch, to_epoch, measured_vase_hours, decay_grade, status
            FROM vase_embargo_versions
            WHERE status = ?
            ORDER BY version_id ASC
            """,
            (STATUS_ACTIVE,),
        )
        return compute_payload_digest({"active_embargoes": rows})[:20]

    def publish_version(
        self,
        version: EmbargoBatchVersion,
    ) -> EmbargoPublishResult:
        """ guard: reject any new active embargo whose [from, to) overlaps an existing active version."""
        from_ep = parse_iso_utc_epoch(version.effective_from)
        to_ep = parse_iso_utc_epoch(version.effective_to)
        if from_ep >= to_ep:
            raise ValueError(
                f"Embargo window must satisfy effective_from < effective_to: "
                f"{version.effective_from} .. {version.effective_to}"
            )

        old_fp = self.compute_active_fingerprint()
        conflicts: list[EmbargoOverlapConflict] = []

        with self._db.transaction() as conn:
            existing_rows = conn.execute(
                """
                SELECT version_id, lot_id, from_epoch, to_epoch, effective_from, effective_to
                FROM vase_embargo_versions
                WHERE lot_id = ? AND status = ? AND version_id != ?
                ORDER BY from_epoch ASC, version_id ASC
                """,
                (version.lot_id, STATUS_ACTIVE, version.version_id),
            ).fetchall()

            for row in existing_rows:
                overlap = half_open_overlap(
                    from_ep,
                    to_ep,
                    float(row["from_epoch"]),
                    float(row["to_epoch"]),
                )
                if overlap is not None:
                    ov_start = to_iso_utc(overlap[0])
                    ov_end = to_iso_utc(overlap[1])
                    detail = (
                        f"Version {version.version_id} [{version.effective_from}, {version.effective_to}) "
                        f"overlaps active {row['version_id']} [{row['effective_from']}, {row['effective_to']}) "
                        f"on [{ov_start}, {ov_end})"
                    )
                    conflict = EmbargoOverlapConflict(
                        candidate_version_id=version.version_id,
                        existing_version_id=str(row["version_id"]),
                        lot_id=version.lot_id,
                        overlap_start=ov_start,
                        overlap_end=ov_end,
                        detail=detail,
                    )
                    conflicts.append(conflict)
                    conn.execute(
                        """
                        INSERT INTO vase_embargo_conflicts (
                            candidate_version_id, existing_version_id, lot_id,
                            overlap_start, overlap_end, detail
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            conflict.candidate_version_id,
                            conflict.existing_version_id,
                            conflict.lot_id,
                            conflict.overlap_start,
                            conflict.overlap_end,
                            conflict.detail,
                        ),
                    )

            if conflicts:
                return EmbargoPublishResult(
                    accepted=False,
                    status=STATUS_OVERLAP_CONFLICT,
                    version_id=version.version_id,
                    embargo_fingerprint=old_fp,
                    fingerprint_changed=False,
                    conflicts=tuple(conflicts),
                )

            conn.execute(
                """
                INSERT INTO vase_embargo_versions (
                    version_id, lot_id, cultivar_code, origin_hub,
                    effective_from, effective_to, from_epoch, to_epoch,
                    measured_vase_hours, decay_grade, embargo_reason,
                    published_by, status, interval_mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(version_id) DO UPDATE SET
                    lot_id=excluded.lot_id,
                    cultivar_code=excluded.cultivar_code,
                    origin_hub=excluded.origin_hub,
                    effective_from=excluded.effective_from,
                    effective_to=excluded.effective_to,
                    from_epoch=excluded.from_epoch,
                    to_epoch=excluded.to_epoch,
                    measured_vase_hours=excluded.measured_vase_hours,
                    decay_grade=excluded.decay_grade,
                    embargo_reason=excluded.embargo_reason,
                    published_by=excluded.published_by,
                    status=excluded.status,
                    interval_mode=excluded.interval_mode
                """,
                (
                    version.version_id,
                    version.lot_id,
                    version.cultivar_code,
                    version.origin_hub,
                    to_iso_utc(from_ep),
                    to_iso_utc(to_ep),
                    from_ep,
                    to_ep,
                    float(version.measured_vase_hours),
                    version.decay_grade,
                    version.embargo_reason,
                    version.published_by,
                    STATUS_ACTIVE,
                    INTERVAL_CONVENTION,
                ),
            )

        new_fp = self.compute_active_fingerprint()
        self._notify_listeners(old_fp, new_fp)
        return EmbargoPublishResult(
            accepted=True,
            status=STATUS_ACTIVE,
            version_id=version.version_id,
            embargo_fingerprint=new_fp,
            fingerprint_changed=(old_fp != new_fp),
            conflicts=(),
        )

    def revoke_version(self, version_id: str) -> tuple[bool, str]:
        old_fp = self.compute_active_fingerprint()
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE vase_embargo_versions
                SET status = ?
                WHERE version_id = ? AND status = ?
                """,
                (STATUS_REVOKED, version_id, STATUS_ACTIVE),
            )
            changed = cur.rowcount > 0
        new_fp = self.compute_active_fingerprint()
        if changed:
            self._notify_listeners(old_fp, new_fp)
        return changed, new_fp

    def evaluate_lot_at(
        self,
        lot_id: str,
        as_of_ts: str,
        base_vase_hours: float | None = None,
        min_vase_hours: float = 48.0,
    ) -> EmbargoLookupDecision:
        as_of_ep = parse_iso_utc_epoch(as_of_ts)
        fp = self.compute_active_fingerprint()
        rows = self._db.fetch_all(
            """
            SELECT version_id, decay_grade, measured_vase_hours, embargo_reason
            FROM vase_embargo_versions
            WHERE lot_id = ? AND status = ? AND from_epoch <= ? AND ? < to_epoch
            ORDER BY version_id ASC
            """,
            (lot_id, STATUS_ACTIVE, as_of_ep, as_of_ep),
        )
        if rows:
            top = rows[0]
            return EmbargoLookupDecision(
                lot_id=lot_id,
                as_of_ts=to_iso_utc(as_of_ep),
                embargoed=True,
                matched_version_id=str(top["version_id"]),
                decay_grade=str(top["decay_grade"]),
                measured_vase_hours=float(top["measured_vase_hours"]),
                reason=str(top["embargo_reason"]),
                embargo_fingerprint=fp,
            )
        if base_vase_hours is not None and float(base_vase_hours) < float(min_vase_hours):
            return EmbargoLookupDecision(
                lot_id=lot_id,
                as_of_ts=to_iso_utc(as_of_ep),
                embargoed=True,
                matched_version_id=None,
                decay_grade="VASE_FLOOR_BELOW_MIN",
                measured_vase_hours=float(base_vase_hours),
                reason=f"Base vase life {base_vase_hours:.1f}h below threshold {min_vase_hours:.1f}h",
                embargo_fingerprint=fp,
            )
        return EmbargoLookupDecision(
            lot_id=lot_id,
            as_of_ts=to_iso_utc(as_of_ep),
            embargoed=False,
            matched_version_id=None,
            decay_grade=None,
            measured_vase_hours=base_vase_hours,
            reason="CLEAR",
            embargo_fingerprint=fp,
        )

    def list_versions(self, active_only: bool = True) -> list[EmbargoBatchVersion]:
        if active_only:
            rows = self._db.fetch_all(
                """
                SELECT * FROM vase_embargo_versions
                WHERE status = ?
                ORDER BY from_epoch ASC, version_id ASC
                """,
                (STATUS_ACTIVE,),
            )
        else:
            rows = self._db.fetch_all(
                """
                SELECT * FROM vase_embargo_versions
                ORDER BY from_epoch ASC, version_id ASC
                """
            )
        return [EmbargoBatchVersion.from_dict(r) for r in rows]

    def list_conflicts(self) -> list[EmbargoOverlapConflict]:
        rows = self._db.fetch_all(
            """
            SELECT candidate_version_id, existing_version_id, lot_id,
                   overlap_start, overlap_end, detail
            FROM vase_embargo_conflicts
            ORDER BY id ASC
            """
        )
        return [
            EmbargoOverlapConflict(
                candidate_version_id=str(r["candidate_version_id"]),
                existing_version_id=str(r["existing_version_id"]),
                lot_id=str(r["lot_id"]),
                overlap_start=str(r["overlap_start"]),
                overlap_end=str(r["overlap_end"]),
                detail=str(r["detail"]),
            )
            for r in rows
        ]

    def snapshot_summary(self) -> EmbargoSnapshotSummary:
        active = self.list_versions(active_only=True)
        conflicts = self.list_conflicts()
        return EmbargoSnapshotSummary(
            embargo_fingerprint=self.compute_active_fingerprint(),
            active_count=len(active),
            conflict_count=len(conflicts),
            active_lot_ids=tuple(sorted({v.lot_id for v in active})),
            active_version_ids=tuple(sorted(v.version_id for v in active)),
        )
