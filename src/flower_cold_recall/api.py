"""Standard-library ThreadingHTTPServer API and pure dispatch layer for flower_cold_recall."""

from __future__ import annotations

import json
import os
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import parse_qs, urlparse

from .bouquet_recall_ranker import BouquetRecallRankerService
from .core import (
    ColdChainDatabase,
    default_policy_path,
    default_sample_dir,
    load_policy_config,
)
from .floral_drop_ledger import FloralDropLedgerService
from .floral_query_matcher import (
    FloralLotProfile,
    FloralQueryMatcherService,
    FloristOrderHistory,
    FloristSearchQuery,
)
from .flight_route_gate import FlightRouteGateService
from .hybrid_flower_fusion import HybridFlowerFusionService
from .morning_market_sourcing import (
    MorningMarketSourcingService,
    MorningSourcingStore,
    build_lineage_key,
)
from .packing_quota_filter import PackingQuotaFilterService
from .vase_life_embargo import VaseLifeEmbargoService

ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness probe and active WAL/fingerprint state"},
    {"method": "GET", "path": "/routes", "summary": "List registered API endpoints"},
    {"method": "POST", "path": "/api/recall/match", "summary": "M1 point-in-time three-channel floral recall"},
    {"method": "POST", "path": "/api/fusion/calibrate", "summary": "M2 quantile + RRF calibration and LogSumExp check"},
    {"method": "GET", "path": "/api/routes/suspensions", "summary": "M3 list active cold-chain flight rules"},
    {"method": "POST", "path": "/api/routes/evaluate", "summary": "M3 arbitrate flight route suspension at timestamp"},
    {"method": "GET", "path": "/api/embargo/versions", "summary": "M4 list vase-life embargo versions and conflicts"},
    {"method": "POST", "path": "/api/embargo/publish", "summary": "M4 publish new vase-life embargo version with overlap guard"},
    {"method": "POST", "path": "/api/packing/filter", "summary": "M5 validate carton/weight quotas and zero-safe metrics"},
    {"method": "POST", "path": "/api/bouquet/rank", "summary": "M6 fulfillment-aware bouquet ranking with IPS debias and ledger record"},
    {"method": "GET", "path": "/api/ledger/summary", "summary": "M7 conservation ledger summary and drop attribution breakdown"},
    {"method": "POST", "path": "/api/ledger/export", "summary": "M7 atomic JSON export of conservation ledger"},
    {"method": "POST", "path": "/api/sourcing/run", "summary": "M8 versioned morning-market sourcing with late-backfill adjudication"},
    {"method": "POST", "path": "/api/sourcing/lineage", "summary": "M8 list immutable sourcing-version lineage for an order"},
    {"method": "POST", "path": "/api/sourcing/finalize", "summary": "M8 seal an open sourcing order against further revisions"},
)


class FloralRecallRuntime:
    """Wires all 7 independent domain services over a shared SQLite WAL database and sample state."""

    def __init__(
        self,
        db_path: str | Path,
        policy_path: str | Path | None = None,
        sample_dir: str | Path | None = None,
        *,
        bootstrap_samples: bool = True,
    ) -> None:
        self.db_path = Path(db_path)
        self.sample_dir = Path(sample_dir) if sample_dir is not None else default_sample_dir()
        self.policy = load_policy_config(policy_path or default_policy_path())
        self.db = ColdChainDatabase(self.db_path)

        self.matcher = FloralQueryMatcherService(self.policy.get("channels", {}))
        self.fusion = HybridFlowerFusionService(self.policy)
        self.embargo = VaseLifeEmbargoService(self.db)
        self.route_gate = FlightRouteGateService(self.db)
        fulfillment_cfg = self.policy.get("fulfillment", {})
        self.quota = PackingQuotaFilterService(
            default_max_cartons=int(fulfillment_cfg.get("default_max_cartons_per_route", 18)),
            default_max_weight_kg=float(fulfillment_cfg.get("default_max_weight_kg_per_route", 240.0)),
        )
        self.ranker = BouquetRecallRankerService(
            fusion_service=self.fusion,
            route_gate_service=self.route_gate,
            embargo_service=self.embargo,
            quota_service=self.quota,
            policy=self.policy,
        )
        self.ledger = FloralDropLedgerService(self.db)

        # M8: versioned morning-market sourcing with late-backfill arbitration on top of M1-M7.
        self.sourcing_store = MorningSourcingStore(self.db)
        self.sourcing = MorningMarketSourcingService(
            db_store=self.sourcing_store,
            matcher=self.matcher,
            ranker=self.ranker,
            ledger=self.ledger,
        )

        # Propagate M4 embargo fingerprint updates into M3 flight schedule binding automatically.
        self.embargo.on_fingerprint_change(
            lambda _old, new_fp: self.route_gate.sync_embargo_fingerprint(new_fp)
        )

        self.catalog_lots: list[FloralLotProfile] = []
        self.order_history: list[FloristOrderHistory] = []
        self.sample_queries: list[FloristSearchQuery] = []
        if bootstrap_samples and self.sample_dir.is_dir():
            self.load_sample_state()

    def _read_sample_json(self, filename: str) -> dict[str, Any]:
        path = self.sample_dir / filename
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def load_sample_state(self) -> None:
        cat_data = self._read_sample_json("floral_catalog_scores.json")
        self.catalog_lots = [FloralLotProfile.from_dict(x) for x in cat_data.get("lots", [])]
        self.order_history = [
            FloristOrderHistory.from_dict(x) for x in cat_data.get("repurchase_orders", [])
        ]

        query_data = self._read_sample_json("florist_queries_normal.json")
        self.sample_queries = [
            FloristSearchQuery.from_dict(q) for q in query_data.get("queries", [])
        ]
        self.quota.load_quotas_from_payload(query_data.get("route_quotas", []))

        embargo_data = self._read_sample_json("vase_life_embargo_batches.json")
        if not self.embargo.list_versions(active_only=False):
            self.embargo.publish_batch(embargo_data.get("normal_versions", []))

        flight_data = self._read_sample_json("flight_route_suspensions.json")
        if not self.route_gate.list_rules():
            self.route_gate.load_rules(
                flight_data.get("rules", []),
                schedule_version=str(flight_data.get("schedule_version", "air-coldchain-default")),
                embargo_fingerprint=self.embargo.active_fingerprint(),
            )
        else:
            self.route_gate.sync_embargo_fingerprint(self.embargo.active_fingerprint())

    def execute_end_to_end_query(
        self,
        query: FloristSearchQuery,
        *,
        record_ledger: bool = True,
    ) -> dict[str, Any]:
        bundle = self.matcher.recall(query, self.catalog_lots, self.order_history)
        ranked = self.ranker.rank_deliverable_bouquets(query, bundle)
        ledger_rec = self.ledger.record(ranked) if record_ledger else None
        return {
            "recall_summary": {
                "query_id": bundle.query_id,
                "recalled_lot_count": len(bundle.all_recalled_lot_ids()),
                "excluded_future_lot_ids": list(bundle.excluded_future_lot_ids),
                "excluded_future_order_count": bundle.excluded_future_order_count,
            },
            "ranking": ranked.to_dict(),
            "ledger_record": ledger_rec.to_dict() if ledger_rec is not None else None,
        }

    def execute_versioned_sourcing(
        self,
        query: FloristSearchQuery,
        catalog_lots: Sequence[FloralLotProfile] | None = None,
        order_history: Sequence[FloristOrderHistory] | None = None,
        *,
        record_ledger: bool = True,
        top_k: int | None = None,
        now_ts: str | None = None,
    ) -> dict[str, Any]:
        """M8 entry: run sourcing under an immutable, re-verifiable version lineage."""
        lots = list(self.catalog_lots if catalog_lots is None else catalog_lots)
        orders = list(self.order_history if order_history is None else order_history)
        report = self.sourcing.run_sourcing(
            query,
            lots,
            orders,
            top_k=top_k,
            record_ledger=record_ledger,
            now_ts=now_ts,
        )
        return report.to_dict()


def dispatch(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    runtime: FloralRecallRuntime,
) -> tuple[int, dict[str, Any]]:
    """Pure HTTP route dispatcher returning (status_code, response_dict) for server and tests."""
    verb = method.upper().strip()
    parsed = urlparse(path)
    route_path = parsed.path.rstrip("/") or "/"
    query_params = parse_qs(parsed.query)
    body = payload if isinstance(payload, dict) else {}

    try:
        if verb == "GET" and route_path == "/healthz":
            return HTTPStatus.OK, {
                "status": "ok",
                "service": "flower_cold_recall",
                "db_journal_mode": runtime.db.journal_mode,
                "embargo_fingerprint": runtime.embargo.active_fingerprint(),
                "route_fingerprint": runtime.route_gate.active_fingerprint(),
                "catalog_lots": len(runtime.catalog_lots),
                "cache_entries": runtime.ranker.cache_size(),
            }

        if verb == "GET" and route_path == "/routes":
            return HTTPStatus.OK, {"routes": list(ROUTE_CATALOG)}

        if verb == "POST" and route_path == "/api/recall/match":
            query = FloristSearchQuery.from_dict(body.get("query", body))
            lots = (
                [FloralLotProfile.from_dict(x) for x in body["lots"]]
                if "lots" in body
                else runtime.catalog_lots
            )
            orders = (
                [FloristOrderHistory.from_dict(x) for x in body["orders"]]
                if "orders" in body
                else runtime.order_history
            )
            bundle = runtime.matcher.recall(query, lots, orders)
            return HTTPStatus.OK, bundle.to_dict()

        if verb == "POST" and route_path == "/api/fusion/calibrate":
            if "logits" in body and "channels" not in body:
                report = runtime.fusion.check_logit_stability(
                    body["logits"],
                    temperature=float(body.get("temperature", 1.0)),
                )
                return HTTPStatus.OK, report.to_dict()
            outcome = runtime.fusion.fuse_channel_payload(
                query_id=str(body.get("query_id", "API-FUSION")),
                raw_channels=body.get("channels", {}),
            )
            return HTTPStatus.OK, outcome.to_dict()

        if verb == "GET" and route_path == "/api/routes/suspensions":
            origin = query_params.get("origin_hub", [None])[0]
            dest = query_params.get("dest_hub", [None])[0]
            rules = runtime.route_gate.list_rules(origin_hub=origin, dest_hub=dest)
            return HTTPStatus.OK, {
                "route_fingerprint": runtime.route_gate.active_fingerprint(),
                "rule_count": len(rules),
                "rules": [r.to_dict() for r in rules],
            }

        if verb == "POST" and route_path == "/api/routes/evaluate":
            decision = runtime.route_gate.evaluate_route(
                origin_hub=str(body["origin_hub"]),
                dest_hub=str(body["dest_hub"]),
                as_of_ts=str(body["as_of_ts"]),
            )
            return HTTPStatus.OK, decision.to_dict()

        if verb == "GET" and route_path == "/api/embargo/versions":
            active_only = query_params.get("active_only", ["true"])[0].lower() != "false"
            versions = runtime.embargo.list_versions(active_only=active_only)
            conflicts = runtime.embargo.list_conflicts()
            return HTTPStatus.OK, {
                "embargo_fingerprint": runtime.embargo.active_fingerprint(),
                "versions": [v.to_dict() for v in versions],
                "conflicts": [c.to_dict() for c in conflicts],
            }

        if verb == "POST" and route_path == "/api/embargo/publish":
            pub = runtime.embargo.publish_from_dict(body)
            status = HTTPStatus.OK if pub.accepted else HTTPStatus.CONFLICT
            return status, pub.to_dict()

        if verb == "POST" and route_path == "/api/packing/filter":
            outcome = runtime.quota.filter_from_payload(
                specs_payload=body.get("candidates", []),
                quotas_payload=body.get("route_quotas"),
            )
            metrics = runtime.quota.evaluate_metrics(
                deliverable_lot_ids=outcome.passed_lot_ids,
                relevant_lot_ids=body.get("relevant_lot_ids", ()),
                recalled_count=len(body.get("candidates", [])),
                top_k=int(body.get("top_k", 5)),
            )
            return HTTPStatus.OK, {
                "packing": outcome.to_dict(),
                "metrics": metrics.to_dict(),
            }

        if verb == "POST" and route_path == "/api/bouquet/rank":
            query = FloristSearchQuery.from_dict(body.get("query", body))
            record_flag = bool(body.get("record_ledger", True))
            result = runtime.execute_end_to_end_query(query, record_ledger=record_flag)
            return HTTPStatus.OK, result

        if verb == "GET" and route_path == "/api/ledger/summary":
            run_id = query_params.get("run_id", [None])[0]
            summary = runtime.ledger.summary(run_id=run_id)
            return HTTPStatus.OK, summary.to_dict()

        if verb == "POST" and route_path == "/api/ledger/export":
            target = body.get("export_path")
            if not target:
                tmp_dir = Path(os.environ.get("FCR_EXPORT_DIR", tempfile.gettempdir()))
                target = str(tmp_dir / "floral_drop_ledger_export.json")
            receipt = runtime.ledger.export_json(
                target_path=target,
                run_id=body.get("run_id"),
            )
            return HTTPStatus.OK, receipt.to_dict()

        if verb == "POST" and route_path == "/api/sourcing/run":
            query = FloristSearchQuery.from_dict(body.get("query", body))
            record_flag = bool(body.get("record_ledger", True))
            top_k = body.get("top_k")
            lots = (
                [FloralLotProfile.from_dict(x) for x in body["lots"]]
                if "lots" in body
                else None
            )
            orders = (
                [FloristOrderHistory.from_dict(x) for x in body["orders"]]
                if "orders" in body
                else None
            )
            report = runtime.execute_versioned_sourcing(
                query,
                lots,
                orders,
                record_ledger=record_flag,
                top_k=int(top_k) if top_k is not None else None,
                now_ts=body.get("now_ts"),
            )
            return HTTPStatus.OK, report

        if verb == "POST" and route_path == "/api/sourcing/lineage":
            query = FloristSearchQuery.from_dict(body.get("query", body))
            lineage = runtime.sourcing.get_lineage(query)
            return HTTPStatus.OK, {
                "lineage_key": build_lineage_key(query),
                "query_id": query.query_id,
                "version_count": len(lineage),
                "versions": [v.to_dict() for v in lineage],
            }

        if verb == "POST" and route_path == "/api/sourcing/finalize":
            query = FloristSearchQuery.from_dict(body.get("query", body))
            sealed = runtime.sourcing.finalize_order(query)
            if sealed is None:
                return HTTPStatus.CONFLICT, {
                    "error": "FINALIZE_REJECTED",
                    "message": "未找到开放中的查花版本，无法封板",
                }
            return HTTPStatus.OK, {"finalized": True, "version": sealed.to_dict()}

        return HTTPStatus.NOT_FOUND, {
            "error": "NOT_FOUND",
            "message": f"No route registered for {verb} {route_path}",
        }
    except (KeyError, ValueError, TypeError) as exc:
        return HTTPStatus.BAD_REQUEST, {
            "error": "INVALID_REQUEST",
            "message": str(exc),
        }


def build_http_server(
    host: str,
    port: int,
    runtime: FloralRecallRuntime,
) -> ThreadingHTTPServer:
    class FloralRequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = (json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            status, body = dispatch("GET", self.path, None, runtime=runtime)
            self._send_json(status, body)

        def do_POST(self) -> None:  # noqa: N802
            content_len = int(self.headers.get("Content-Length", "0"))
            raw_bytes = self.rfile.read(content_len) if content_len > 0 else b"{}"
            try:
                parsed_body = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
            except json.JSONDecodeError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "MALFORMED_JSON", "message": str(exc)},
                )
                return
            status, body = dispatch("POST", self.path, parsed_body, runtime=runtime)
            self._send_json(status, body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), FloralRequestHandler)


def main() -> int:
    host = os.environ.get("FCR_HOST", "0.0.0.0")
    port = int(os.environ.get("FCR_PORT", "8000"))
    db_path = os.environ.get("FCR_DB_PATH", "./data/flower_cold_recall.sqlite3")
    runtime = FloralRecallRuntime(db_path=db_path)
    server = build_http_server(host, port, runtime)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
