"""M8 morning-market sourcing service: versioned, re-verifiable 查花 with late-backfill arbitration.

Adjudication rule (system decision):
  * A fact whose ``ingested_ts`` (when it actually entered the system) is later than the prior
    sourcing run is a *late-arriving backfill*.
  * If the backfilled fact still belongs to the historical point-in-time window of the old
    order (event ts < query ts) and that order's head version is OPEN, it forms a **revision of
    the old order**: the old version is frozen as SUPERSEDED (never rewritten) and a new
    revision_seq version is produced with an explicit parent lineage and the backfill list.
  * If the fact belongs to a later period (event ts >= query ts), or the old order is already
    FINALIZED, it produces a **new-period result**; the historical version stays frozen and the
    repurchase signal is only consumed by later sourcing runs.
  * Gate facts (embargo / route / quota / policy) follow the same OPEN-vs-FINALIZED rule.
  * Re-running the exact same fact set returns the stored version (UNCHANGED) and never inserts
    a duplicate flower-list or ledger record.
"""

from __future__ import annotations

import time
from typing import Callable, Sequence

from ..bouquet_recall_ranker.service import BouquetRecallRankerService
from ..core.coldchain_db import compute_payload_digest, parse_iso_utc_epoch, to_iso_utc
from ..floral_drop_ledger.service import FloralDropLedgerService
from ..floral_query_matcher.contracts import (
    FloralLotProfile,
    FloristOrderHistory,
    FloristSearchQuery,
)
from ..floral_query_matcher.service import FloralQueryMatcherService
from .contracts import (
    ADJUDICATION_INITIAL,
    ADJUDICATION_NEW_PERIOD,
    ADJUDICATION_REVISION,
    ADJUDICATION_UNCHANGED,
    BACKFILL_KIND_LOT,
    BACKFILL_KIND_ORDER,
    VERSION_STATUS_FINALIZED,
    VERSION_STATUS_OPEN,
    BackfillFact,
    SourcingRunReport,
    SourcingVersion,
)
from .version_store import MorningSourcingStore


def build_lineage_key(query: FloristSearchQuery) -> str:
    """One order lineage per query identity + point-in-time evaluation timestamp."""
    return compute_payload_digest(
        {
            "query_id": query.query_id,
            "florist_id": query.florist_id,
            "query_ts": query.query_ts,
            "dest_hub": query.dest_hub,
        }
    )[:20]


class MorningMarketSourcingService:
    """Orchestrates M1-M7 under an explicit, immutable sourcing-version lineage."""

    def __init__(
        self,
        *,
        db_store: MorningSourcingStore,
        matcher: FloralQueryMatcherService,
        ranker: BouquetRecallRankerService,
        ledger: FloralDropLedgerService,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self._store = db_store
        self._matcher = matcher
        self._ranker = ranker
        self._ledger = ledger
        self._clock = clock or (lambda: to_iso_utc(time.time()))

    # -- public API -------------------------------------------------------------------------

    def run_sourcing(
        self,
        query: FloristSearchQuery,
        catalog_lots: Sequence[FloralLotProfile],
        order_history: Sequence[FloristOrderHistory],
        *,
        top_k: int | None = None,
        record_ledger: bool = True,
        now_ts: str | None = None,
    ) -> SourcingRunReport:
        run_ts = now_ts or self._clock()
        lineage_key = build_lineage_key(query)
        head = self._store.head_version(lineage_key)

        # --- Initial run: no prior version of this order exists yet. ---------------------
        if head is None:
            return self._create_version(
                query=query,
                catalog_lots=catalog_lots,
                order_history=order_history,
                lineage_key=lineage_key,
                revision_seq=1,
                parent_version_id=None,
                status=VERSION_STATUS_OPEN,
                adjudication=ADJUDICATION_INITIAL,
                adjudication_reason="首次查花，建立可复核的初始版本",
                reference_run_ts=run_ts,
                run_ts=run_ts,
                top_k=top_k,
                record_ledger=record_ledger,
                detected_backfills=(),
            )

        # --- Re-run of an existing order: detect what arrived after the prior run. -------
        backfills = self._detect_backfills(
            catalog_lots=catalog_lots,
            order_history=order_history,
            query=query,
            reference_run_ts=head.run_ts,
        )
        gate_fps = self._ranker.snapshot_gate_fingerprints(top_k=top_k)
        recall_digest = self._recall_fact_digest(query, catalog_lots, order_history)
        gate_digest = compute_payload_digest(gate_fps)[:20]
        fact_digest = compute_payload_digest(
            {"recall": recall_digest, "gate": gate_digest}
        )[:20]

        # Same version of the facts -> identical, reviewable result; no new ledger rows.
        if fact_digest == head.fact_digest:
            return SourcingRunReport(
                version=head,
                lineage=tuple(self._store.load_lineage(lineage_key)),
                backfills=(),
                created_new_version=False,
                ledger_recorded=False,
                ledger_run_id=None,
                decision=ADJUDICATION_UNCHANGED,
                decision_reason="查花版本事实摘要未变化，原样返回冻结结果，花单与台账不新增重复记录",
            )

        late_historical = [b for b in backfills if self._is_historical(b, query)]
        late_future = [b for b in backfills if not self._is_historical(b, query)]
        gate_changed = gate_digest != head.gate_fact_digest

        # --- FINALIZED orders can never be amended; everything becomes a new period. ------
        if head.status == VERSION_STATUS_FINALIZED:
            return self._adjudicate_new_period(
                query=query,
                catalog_lots=catalog_lots,
                order_history=order_history,
                lineage_key=lineage_key,
                head=head,
                run_ts=run_ts,
                top_k=top_k,
                record_ledger=record_ledger,
                backfills=backfills,
                gate_changed=gate_changed,
                reason="原查花版本已封板(FINALIZED)，晚到补录不得改写旧单，裁定为新一期结果",
            )

        # --- OPEN order: historical late facts (or gate changes) revise the old order. ----
        if late_historical or gate_changed:
            reason_parts: list[str] = []
            if late_historical:
                ids = ", ".join(sorted({b.ref_id for b in late_historical}))
                reason_parts.append(f"晚到且仍属原查花历史窗口的补录[{ids}]")
            if gate_changed:
                reason_parts.append("禁售/航线/配额/策略门控事实发生变更")
            reason = "；".join(reason_parts) + "，旧单仍开放，裁定为旧单修订(原版本冻结为SUPERSEDED)"
            return self._create_version(
                query=query,
                catalog_lots=catalog_lots,
                order_history=order_history,
                lineage_key=lineage_key,
                revision_seq=head.revision_seq + 1,
                parent_version_id=head.version_id,
                status=VERSION_STATUS_OPEN,
                adjudication=ADJUDICATION_REVISION,
                adjudication_reason=reason,
                reference_run_ts=head.run_ts,
                run_ts=run_ts,
                top_k=top_k,
                record_ledger=record_ledger,
                detected_backfills=backfills,
                supersede_head=head.version_id,
                recall_digest=recall_digest,
                gate_fps=gate_fps,
                gate_digest=gate_digest,
                fact_digest=fact_digest,
            )

        # --- Only future-period facts arrived: they cannot amend the historical order. ----
        return self._adjudicate_new_period(
            query=query,
            catalog_lots=catalog_lots,
            order_history=order_history,
            lineage_key=lineage_key,
            head=head,
            run_ts=run_ts,
            top_k=top_k,
            record_ledger=record_ledger,
            backfills=backfills,
            gate_changed=gate_changed,
            reason=(
                "晚到补录事件时间不早于原查花时点(属未来期)，不构成旧单修订，"
                "裁定为新一期结果；历史复购分保持冻结"
                if late_future
                else "事实集合变化但不构成可修订的历史补录，裁定为新一期结果"
            ),
        )

    def finalize_order(self, lineage_key_or_query: str | FloristSearchQuery) -> SourcingVersion | None:
        """Seal an open order so subsequent backfills can no longer amend it."""
        lineage_key = (
            build_lineage_key(lineage_key_or_query)
            if isinstance(lineage_key_or_query, FloristSearchQuery)
            else lineage_key_or_query
        )
        head = self._store.head_version(lineage_key)
        if head is None or head.status != VERSION_STATUS_OPEN:
            return None
        return self._store.mark_finalized(head.version_id)

    def get_lineage(self, query: FloristSearchQuery) -> list[SourcingVersion]:
        return self._store.load_lineage(build_lineage_key(query))

    # -- adjudication helpers --------------------------------------------------------------

    def _adjudicate_new_period(
        self,
        *,
        query: FloristSearchQuery,
        catalog_lots: Sequence[FloralLotProfile],
        order_history: Sequence[FloristOrderHistory],
        lineage_key: str,
        head: SourcingVersion,
        run_ts: str,
        top_k: int | None,
        record_ledger: bool,
        backfills: Sequence[BackfillFact],
        gate_changed: bool,
        reason: str,
    ) -> SourcingRunReport:
        # A new-period adjudication does not rewrite history: return the frozen historical
        # version unchanged (and write no duplicate ledger row). The new facts will be picked
        # up by subsequent sourcing runs at their own point-in-time.
        return SourcingRunReport(
            version=head,
            lineage=tuple(self._store.load_lineage(lineage_key)),
            backfills=tuple(backfills),
            created_new_version=False,
            ledger_recorded=False,
            ledger_run_id=None,
            decision=ADJUDICATION_NEW_PERIOD,
            decision_reason=reason,
        )

    def _create_version(
        self,
        *,
        query: FloristSearchQuery,
        catalog_lots: Sequence[FloralLotProfile],
        order_history: Sequence[FloristOrderHistory],
        lineage_key: str,
        revision_seq: int,
        parent_version_id: str | None,
        status: str,
        adjudication: str,
        adjudication_reason: str,
        reference_run_ts: str,
        run_ts: str,
        top_k: int | None,
        record_ledger: bool,
        detected_backfills: Sequence[BackfillFact],
        supersede_head: str | None = None,
        recall_digest: str | None = None,
        gate_fps: dict[str, str] | None = None,
        gate_digest: str | None = None,
        fact_digest: str | None = None,
    ) -> SourcingRunReport:
        if recall_digest is None:
            recall_digest = self._recall_fact_digest(query, catalog_lots, order_history)
        if gate_fps is None:
            gate_fps = self._ranker.snapshot_gate_fingerprints(top_k=top_k)
        if gate_digest is None:
            gate_digest = compute_payload_digest(gate_fps)[:20]
        if fact_digest is None:
            fact_digest = compute_payload_digest(
                {"recall": recall_digest, "gate": gate_digest}
            )[:20]

        # Recompute backfills for the initial run against this very run's wall-clock.
        if adjudication == ADJUDICATION_INITIAL:
            detected_backfills = self._detect_backfills(
                catalog_lots=catalog_lots,
                order_history=order_history,
                query=query,
                reference_run_ts=run_ts,
            )

        # One M1->M7 pipeline execution against a single, bound set of facts.
        bundle = self._matcher.recall(query, catalog_lots, order_history)
        deterministic_run_id = f"SRUN-{lineage_key}-R{revision_seq:02d}"
        ranked = self._ranker.rank_deliverable_bouquets(
            query,
            bundle,
            top_k=top_k,
            run_id_override=deterministic_run_id,
        )

        ledger_rec = None
        if record_ledger:
            ledger_rec = self._ledger.record(ranked)

        version_id = f"SV-{lineage_key}-R{revision_seq:02d}"
        backfill_refs = tuple(sorted({b.ref_id for b in detected_backfills}))
        version = SourcingVersion(
            version_id=version_id,
            lineage_key=lineage_key,
            query_id=query.query_id,
            revision_seq=revision_seq,
            status=status,
            parent_version_id=parent_version_id,
            query_ts=query.query_ts,
            run_ts=run_ts,
            run_id=deterministic_run_id,
            fact_digest=fact_digest,
            recall_fact_digest=recall_digest,
            gate_fact_digest=gate_digest,
            embargo_fingerprint=gate_fps["embargo_fingerprint"],
            route_fingerprint=gate_fps["route_fingerprint"],
            quota_fingerprint=gate_fps["quota_fingerprint"],
            policy_fingerprint=gate_fps["policy_fingerprint"],
            cache_key=ranked.cache_key,
            recalled_lot_ids=tuple(bundle.all_recalled_lot_ids()),
            deliverable_lot_ids=tuple(o.lot_id for o in ranked.deliverable_offers),
            dropped_lot_ids=tuple(d.lot_id for d in ranked.dropped_lots),
            backfill_ref_ids=backfill_refs,
            backfill_count=len(detected_backfills),
            adjudication=adjudication,
            adjudication_reason=adjudication_reason,
            ledger_recorded=record_ledger,
            ranked_snapshot=ranked.to_dict(),
        )

        if supersede_head is not None:
            self._store.mark_superseded(supersede_head)
        self._store.upsert_version(version, backfills=tuple(detected_backfills))

        return SourcingRunReport(
            version=version,
            lineage=tuple(self._store.load_lineage(lineage_key)),
            backfills=tuple(detected_backfills),
            created_new_version=True,
            ledger_recorded=record_ledger,
            ledger_run_id=ledger_rec.run_id if ledger_rec is not None else None,
            decision=adjudication,
            decision_reason=adjudication_reason,
        )

    # -- fact hashing & backfill detection -------------------------------------------------

    @staticmethod
    def _recall_fact_digest(
        query: FloristSearchQuery,
        catalog_lots: Sequence[FloralLotProfile],
        order_history: Sequence[FloristOrderHistory],
    ) -> str:
        # Hash the full fact inputs (including ingestion times) so any late backfill changes
        # the digest; point-in-time eligibility is still enforced inside M1 at query time.
        payload = {
            "query": query.to_dict(),
            "lots": sorted((lot.to_dict() for lot in catalog_lots), key=lambda x: x["lot_id"]),
            "orders": sorted(
                (order.to_dict() for order in order_history),
                key=lambda x: (x["order_ts"], x["lot_id"], x["florist_id"]),
            ),
        }
        return compute_payload_digest(payload)[:20]

    @staticmethod
    def _is_historical(fact: BackfillFact, query: FloristSearchQuery) -> bool:
        return parse_iso_utc_epoch(fact.event_ts) < parse_iso_utc_epoch(query.query_ts)

    @staticmethod
    def _detect_backfills(
        *,
        catalog_lots: Sequence[FloralLotProfile],
        order_history: Sequence[FloristOrderHistory],
        query: FloristSearchQuery,
        reference_run_ts: str,
    ) -> tuple[BackfillFact, ...]:
        ref_epoch = parse_iso_utc_epoch(reference_run_ts)
        found: list[BackfillFact] = []

        for lot in catalog_lots:
            ingested = lot.ingested_ts or lot.harvest_ts
            if parse_iso_utc_epoch(ingested) > ref_epoch:
                found.append(
                    BackfillFact(
                        kind=BACKFILL_KIND_LOT,
                        ref_id=lot.lot_id,
                        event_ts=lot.harvest_ts,
                        ingested_ts=ingested,
                        detail=(
                            f"花材批次 {lot.lot_id}({lot.cultivar_code}) 晚到补录："
                            f"事件 {lot.harvest_ts}，入库 {ingested}"
                        ),
                    )
                )

        for order in order_history:
            ingested = order.ingested_ts or order.order_ts
            if parse_iso_utc_epoch(ingested) > ref_epoch:
                found.append(
                    BackfillFact(
                        kind=BACKFILL_KIND_ORDER,
                        ref_id=order.lot_id,
                        event_ts=order.order_ts,
                        ingested_ts=ingested,
                        detail=(
                            f"复购订单 {order.florist_id}/{order.lot_id} 晚到补录："
                            f"事件 {order.order_ts}，入库 {ingested}"
                        ),
                    )
                )

        found.sort(key=lambda b: (b.ingested_ts, b.kind, b.ref_id))
        return tuple(found)
