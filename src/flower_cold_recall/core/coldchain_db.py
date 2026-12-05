"""SQLite WAL connection factory, UTC timestamp normalization, and atomic JSON helpers."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def project_root_dir() -> Path:
    return Path(__file__).resolve().parents[3]


def default_policy_path() -> Path:
    env_val = os.environ.get("FCR_POLICY_PATH")
    if env_val:
        return Path(env_val)
    return project_root_dir() / "configs" / "floral_recall_policy.json"


def default_sample_dir() -> Path:
    env_val = os.environ.get("FCR_SAMPLE_DIR")
    if env_val:
        return Path(env_val)
    return project_root_dir() / "sample_data"


def load_policy_config(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else default_policy_path()
    with target.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError(f"Policy configuration must be a JSON object: {target}")
    return raw


def parse_iso_utc_epoch(ts_value: str | int | float) -> float:
    """Normalize ISO-8601 string (Z or offset) or numeric epoch into UTC epoch seconds."""
    if isinstance(ts_value, (int, float)):
        return float(ts_value)
    text = str(ts_value).strip()
    if not text:
        raise ValueError("Empty timestamp string cannot be parsed")
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.timestamp()


def to_iso_utc(epoch_sec: float) -> str:
    dt = datetime.fromtimestamp(float(epoch_sec), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_payload_digest(payload: Any) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Write JSON atomically via temp file + fsync + os.replace to prevent partial reads."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".fcr_tmp_", suffix=".json", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


class ColdChainDatabase:
    """Thread-safe SQLite WAL database wrapper shared by persistence-backed modules."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_pragmas()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_pragmas(self) -> None:
        with self.transaction() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            self.journal_mode = str(row[0]).lower() if row else "unknown"

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._open_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def execute_script(self, sql_script: str) -> None:
        with self.transaction() as conn:
            conn.executescript(sql_script)

    def fetch_all(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def fetch_one(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(query, params).fetchone()
            return dict(row) if row is not None else None
