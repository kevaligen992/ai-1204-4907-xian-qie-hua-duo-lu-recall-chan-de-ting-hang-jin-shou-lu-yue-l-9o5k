"""Public service facade for M4 vase_life_embargo."""

from __future__ import annotations

from typing import Any, Callable, Sequence

from ..core.coldchain_db import ColdChainDatabase
from .contracts import (
    EmbargoBatchVersion,
    EmbargoLookupDecision,
    EmbargoOverlapConflict,
    EmbargoPublishResult,
    EmbargoSnapshotSummary,
)
from .embargo_registry import VaseLifeEmbargoStore


class VaseLifeEmbargoService:
    """Publishes, audits, and queries post-harvest vase-life decay embargo batches in SQLite WAL."""

    def __init__(self, db: ColdChainDatabase) -> None:
        self._store = VaseLifeEmbargoStore(db)

    def on_fingerprint_change(self, callback: Callable[[str, str], None]) -> None:
        self._store.register_fingerprint_listener(callback)

    def publish(self, version: EmbargoBatchVersion) -> EmbargoPublishResult:
        return self._store.publish_version(version)

    def publish_from_dict(self, payload: dict[str, Any]) -> EmbargoPublishResult:
        return self._store.publish_version(EmbargoBatchVersion.from_dict(payload))

    def publish_batch(
        self,
        payloads: Sequence[dict[str, Any]],
    ) -> list[EmbargoPublishResult]:
        return [self.publish_from_dict(item) for item in payloads]

    def revoke(self, version_id: str) -> dict[str, Any]:
        revoked, new_fp = self._store.revoke_version(version_id)
        return {
            "version_id": version_id,
            "revoked": revoked,
            "embargo_fingerprint": new_fp,
        }

    def evaluate_lot(
        self,
        lot_id: str,
        as_of_ts: str,
        base_vase_hours: float | None = None,
        min_vase_hours: float = 48.0,
    ) -> EmbargoLookupDecision:
        return self._store.evaluate_lot_at(
            lot_id=lot_id,
            as_of_ts=as_of_ts,
            base_vase_hours=base_vase_hours,
            min_vase_hours=min_vase_hours,
        )

    def active_fingerprint(self) -> str:
        return self._store.compute_active_fingerprint()

    def list_versions(self, active_only: bool = True) -> list[EmbargoBatchVersion]:
        return self._store.list_versions(active_only=active_only)

    def list_conflicts(self) -> list[EmbargoOverlapConflict]:
        return self._store.list_conflicts()

    def snapshot_summary(self) -> EmbargoSnapshotSummary:
        return self._store.snapshot_summary()
