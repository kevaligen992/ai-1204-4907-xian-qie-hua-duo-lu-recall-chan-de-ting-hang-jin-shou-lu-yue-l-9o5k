"""SQLite WAL conservation ledger persistence and atomic JSON export for floral recall drops."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..bouquet_recall_ranker.contracts import (
    DROP_CAT_FLIGHT_SUSPENDED,
    DROP_CAT_PACKING_QUOTA,
    DROP_CAT_VASE_EMBARGO,
    RankedBouquetResult,
)
from ..core.coldchain_db import (
    ColdChainDatabase,
    atomic_write_json,
    compute_payload_digest,
)
from .contracts import (
    ConservationAuditError,
    LedgerExportReceipt,
    LedgerRunRecord,
    LedgerSummaryReport,
)

_LEDGER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS floral_recall_runs (
    run_id TEXT PRIMARY KEY,
    query_id TEXT NOT NULL,
    florist_id TEXT NOT NULL,
    dest_hub TEXT NOT NULL,
    as_of_ts TEXT NOT NULL,
    recalled_count INTEGER NOT NULL,
    deliverable_count INTEGER NOT NULL,
    dropped_total INTEGER NOT NULL,
    dropped_vase_embargo INTEGER NOT NULL,
    dropped_flight_suspended INTEGER NOT NULL,
    dropped_packing_quota INTEGER NOT NULL,
    conservation_verified INTEGER NOT NULL,
    cache_status TEXT NOT NULL,
    embargo_fingerprint TEXT NOT NULL,
    route_fingerprint TEXT NOT NULL,
    policy_fingerprint TEXT NOT NULL,
    metric_status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS floral_drop_details (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    lot_id TEXT NOT NULL,
    cultivar_code TEXT NOT NULL,
    origin_hub TEXT NOT NULL,
    dest_hub TEXT NOT NULL,
    drop_category TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    reason_detail TEXT NOT NULL,
    pre_gate_fused_score REAL NOT NULL,
    upstream_ref_id TEXT,
    FOREIGN KEY (run_id) REFERENCES floral_recall_runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_drop_details_run
    ON floral_drop_details (run_id, drop_category);
"""


def verify_result_conservation(result: RankedBouquetResult) -> tuple[int, int, int]:
    """Validate exact conservation: recalled == deliverable + embargo + flight + quota."""
    vase_cnt = 0
    flight_cnt = 0
    quota_cnt = 0
    unknown_cats: list[str] = []

    for rec in result.dropped_lots:
        if rec.drop_category == DROP_CAT_VASE_EMBARGO:
            vase_cnt += 1
        elif rec.drop_category == DROP_CAT_FLIGHT_SUSPENDED:
            flight_cnt += 1
        elif rec.drop_category == DROP_CAT_PACKING_QUOTA:
            quota_cnt += 1
        else:
            unknown_cats.append(rec.drop_category)

    if unknown_cats:
        raise ConservationAuditError(
            f"Unrecognized drop categories in run {result.run_id}: {unknown_cats}"
        )

    dropped_sum = vase_cnt + flight_cnt + quota_cnt
    if result.recalled_count != result.deliverable_count + dropped_sum:
        raise ConservationAuditError(
            f"Conservation violation for run {result.run_id}: "
            f"recalled={result.recalled_count} != deliverable={result.deliverable_count} + dropped={dropped_sum}"
        )
    return vase_cnt, flight_cnt, quota_cnt


class FloralDropLedgerStore:
    """SQLite WAL ledger storing floral recall conservation records and atomic JSON exports."""

    def __init__(self, db: ColdChainDatabase) -> None:
        self._db = db
        self._db.execute_script(_LEDGER_SCHEMA_SQL)

    def record_ranked_run(self, result: RankedBouquetResult) -> LedgerRunRecord:
        vase_cnt, flight_cnt, quota_cnt = verify_result_conservation(result)
        dropped_total = vase_cnt + flight_cnt + quota_cnt
        metric_status = str(result.metrics.get("status_code", "UNKNOWN"))

        with self._db.transaction() as conn:
            conn.execute("DELETE FROM floral_drop_details WHERE run_id = ?", (result.run_id,))
            conn.execute(
                """
                INSERT INTO floral_recall_runs (
                    run_id, query_id, florist_id, dest_hub, as_of_ts,
                    recalled_count, deliverable_count, dropped_total,
                    dropped_vase_embargo, dropped_flight_suspended, dropped_packing_quota,
                    conservation_verified, cache_status,
                    embargo_fingerprint, route_fingerprint, policy_fingerprint, metric_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    query_id=excluded.query_id,
                    florist_id=excluded.florist_id,
                    dest_hub=excluded.dest_hub,
                    as_of_ts=excluded.as_of_ts,
                    recalled_count=excluded.recalled_count,
                    deliverable_count=excluded.deliverable_count,
                    dropped_total=excluded.dropped_total,
                    dropped_vase_embargo=excluded.dropped_vase_embargo,
                    dropped_flight_suspended=excluded.dropped_flight_suspended,
                    dropped_packing_quota=excluded.dropped_packing_quota,
                    conservation_verified=excluded.conservation_verified,
                    cache_status=excluded.cache_status,
                    embargo_fingerprint=excluded.embargo_fingerprint,
                    route_fingerprint=excluded.route_fingerprint,
                    policy_fingerprint=excluded.policy_fingerprint,
                    metric_status=excluded.metric_status
                """,
                (
                    result.run_id,
                    result.query_id,
                    result.florist_id,
                    result.dest_hub,
                    result.as_of_ts,
                    result.recalled_count,
                    result.deliverable_count,
                    dropped_total,
                    vase_cnt,
                    flight_cnt,
                    quota_cnt,
                    1,
                    result.cache_status,
                    result.embargo_fingerprint,
                    result.route_fingerprint,
                    result.policy_fingerprint,
                    metric_status,
                ),
            )
            for drop in result.dropped_lots:
                conn.execute(
                    """
                    INSERT INTO floral_drop_details (
                        run_id, lot_id, cultivar_code, origin_hub, dest_hub,
                        drop_category, reason_code, reason_detail,
                        pre_gate_fused_score, upstream_ref_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        result.run_id,
                        drop.lot_id,
                        drop.cultivar_code,
                        drop.origin_hub,
                        drop.dest_hub,
                        drop.drop_category,
                        drop.reason_code,
                        drop.reason_detail,
                        float(drop.pre_gate_fused_score),
                        drop.upstream_ref_id,
                    ),
                )

        return LedgerRunRecord(
            run_id=result.run_id,
            query_id=result.query_id,
            florist_id=result.florist_id,
            dest_hub=result.dest_hub,
            as_of_ts=result.as_of_ts,
            recalled_count=result.recalled_count,
            deliverable_count=result.deliverable_count,
            dropped_total=dropped_total,
            dropped_vase_embargo=vase_cnt,
            dropped_flight_suspended=flight_cnt,
            dropped_packing_quota=quota_cnt,
            conservation_verified=True,
            cache_status=result.cache_status,
            embargo_fingerprint=result.embargo_fingerprint,
            route_fingerprint=result.route_fingerprint,
            policy_fingerprint=result.policy_fingerprint,
            metric_status=metric_status,
        )

    def load_runs(self, run_id: str | None = None) -> list[LedgerRunRecord]:
        if run_id:
            rows = self._db.fetch_all(
                "SELECT * FROM floral_recall_runs WHERE run_id = ? ORDER BY run_id ASC",
                (run_id,),
            )
        else:
            rows = self._db.fetch_all(
                "SELECT * FROM floral_recall_runs ORDER BY run_id ASC"
            )
        return [
            LedgerRunRecord(
                run_id=str(r["run_id"]),
                query_id=str(r["query_id"]),
                florist_id=str(r["florist_id"]),
                dest_hub=str(r["dest_hub"]),
                as_of_ts=str(r["as_of_ts"]),
                recalled_count=int(r["recalled_count"]),
                deliverable_count=int(r["deliverable_count"]),
                dropped_total=int(r["dropped_total"]),
                dropped_vase_embargo=int(r["dropped_vase_embargo"]),
                dropped_flight_suspended=int(r["dropped_flight_suspended"]),
                dropped_packing_quota=int(r["dropped_packing_quota"]),
                conservation_verified=bool(r["conservation_verified"]),
                cache_status=str(r["cache_status"]),
                embargo_fingerprint=str(r["embargo_fingerprint"]),
                route_fingerprint=str(r["route_fingerprint"]),
                policy_fingerprint=str(r["policy_fingerprint"]),
                metric_status=str(r["metric_status"]),
            )
            for r in rows
        ]

    def load_drop_details(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if run_id:
            return self._db.fetch_all(
                "SELECT * FROM floral_drop_details WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            )
        return self._db.fetch_all("SELECT * FROM floral_drop_details ORDER BY id ASC")

    def build_summary(self, run_id: str | None = None) -> LedgerSummaryReport:
        runs = self.load_runs(run_id=run_id)
        details = self.load_drop_details(run_id=run_id)
        by_category: dict[str, int] = {
            DROP_CAT_VASE_EMBARGO: 0,
            DROP_CAT_FLIGHT_SUSPENDED: 0,
            DROP_CAT_PACKING_QUOTA: 0,
        }
        by_origin: dict[str, int] = {}
        for item in details:
            cat = str(item["drop_category"])
            origin = str(item["origin_hub"])
            by_category[cat] = by_category.get(cat, 0) + 1
            by_origin[origin] = by_origin.get(origin, 0) + 1

        total_recalled = sum(r.recalled_count for r in runs)
        total_deliverable = sum(r.deliverable_count for r in runs)
        total_dropped = sum(r.dropped_total for r in runs)
        all_conserved = all(
            r.conservation_verified and (r.recalled_count == r.deliverable_count + r.dropped_total)
            for r in runs
        )

        return LedgerSummaryReport(
            total_runs=len(runs),
            total_recalled=total_recalled,
            total_deliverable=total_deliverable,
            total_dropped=total_dropped,
            dropped_by_category=by_category,
            dropped_by_origin_hub=by_origin,
            all_runs_conserved=all_conserved,
            runs=tuple(runs),
        )

    def export_atomic_json(
        self,
        target_path: str | Path,
        run_id: str | None = None,
    ) -> LedgerExportReceipt:
        summary = self.build_summary(run_id=run_id)
        details = self.load_drop_details(run_id=run_id)
        payload = {
            "ledger_summary": summary.to_dict(),
            "drop_details": details,
        }
        dest = atomic_write_json(target_path, payload)
        digest = compute_payload_digest(payload)
        return LedgerExportReceipt(
            export_path=str(dest),
            run_count=summary.total_runs,
            drop_detail_count=len(details),
            payload_sha256=digest,
            conservation_exact=(
                summary.total_recalled == summary.total_deliverable + summary.total_dropped
            ),
        )
