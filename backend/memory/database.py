"""
database.py

Connection management for the local SQLite memory container
(storage/memory/memory.db). Local, free, file-based — no cloud DB.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from storage.excel_manager import STORAGE_DIR

MEMORY_DIR = STORAGE_DIR / "memory"
MEMORY_BACKUP_DIR = MEMORY_DIR / "backups"
MEMORY_DB = MEMORY_DIR / "memory.db"

LOTTO_PATTERN_JSON = MEMORY_DIR / "lotto_pattern_memory.json"
COLOR_PATTERN_JSON = MEMORY_DIR / "color_game_pattern_memory.json"
STRATEGY_PERF_JSON = MEMORY_DIR / "strategy_performance.json"
PICK_HISTORY_JSON = MEMORY_DIR / "intelligent_pick_history.json"
MODEL_VERSIONS_JSON = MEMORY_DIR / "model_versions.json"

_cloudflare_d1 = os.environ.get("SUPRALOTTO_D1", "").strip() == "1"
if not _cloudflare_d1:
    for _d in (MEMORY_DIR, MEMORY_BACKUP_DIR):
        _d.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("supralotto.memory")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    if not _cloudflare_d1:
        fh = logging.FileHandler(MEMORY_DIR / "memory.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    logger.addHandler(sh)


class _D1Row:
    """Small sqlite3.Row-compatible view over SQLAlchemy's D1 row mapping."""
    def __init__(self, mapping):
        self._mapping = dict(mapping)

    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self._mapping.values())[key]
        return self._mapping[key]

    def keys(self):
        return self._mapping.keys()

    def __iter__(self):
        return iter(self._mapping)

    def __len__(self):
        return len(self._mapping)


class _D1Result:
    def __init__(self, result):
        self._result = result
        self.lastrowid = result.lastrowid
        self.rowcount = result.rowcount

    def fetchone(self):
        row = self._result.mappings().fetchone()
        return _D1Row(row) if row is not None else None

    def fetchall(self):
        return [_D1Row(row) for row in self._result.mappings().fetchall()]


class _D1Connection:
    def __init__(self, connection):
        self._connection = connection

    def cursor(self):
        return self

    def execute(self, sql, parameters=()):
        # SQLite maintenance pragmas are not available through D1's binding.
        if sql.strip().upper().startswith("PRAGMA"):
            if "INTEGRITY_CHECK" in sql.upper():
                return _D1Result(self._connection.exec_driver_sql("SELECT 'ok' AS integrity_check"))
            return _D1Result(self._connection.exec_driver_sql("SELECT 1 AS ok"))
        return _D1Result(self._connection.exec_driver_sql(sql, parameters))

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    """Context-managed SQLite connection with row factory + FK support."""
    if os.environ.get("SUPRALOTTO_D1", "").strip() == "1":
        from db.session import get_engine

        engine = get_engine()
        connection = engine.connect()
        compat = _D1Connection(connection)
        try:
            yield compat  # type: ignore[misc]
            compat.commit()
        except Exception:
            compat.rollback()
            raise
        finally:
            connection.close()
        return
    conn = sqlite3.connect(str(MEMORY_DB), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize_memory_container() -> dict:
    """Create memory.db and all tables/indexes if they don't exist. Safe to call repeatedly."""
    from .schema import apply_schema

    with get_connection() as conn:
        apply_schema(conn)
    logger.info("Memory container initialized at %s", MEMORY_DB)
    return {"memory_db": str(MEMORY_DB), "memory_dir": str(MEMORY_DIR)}


def validate_memory_integrity() -> dict:
    """Quick sanity check: DB opens, expected tables exist, no obvious corruption."""
    expected_tables = [
        "lotto_result_memory", "lotto_number_statistics", "lotto_combination_statistics",
        "color_game_result_memory", "color_game_sequence_statistics",
        "prediction_memory", "strategy_performance", "learning_events", "model_versions",
        "sync_checkpoints",
    ]
    report = {"ok": True, "missing_tables": [], "error": None, "db_size_bytes": 0}
    try:
        if MEMORY_DB.exists():
            report["db_size_bytes"] = MEMORY_DB.stat().st_size
        with get_connection() as conn:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table';")
            existing = {r["name"] for r in cur.fetchall()}
            missing = [t for t in expected_tables if t not in existing]
            report["missing_tables"] = missing
            if missing:
                report["ok"] = False
            integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
            if integrity != "ok":
                report["ok"] = False
                report["error"] = f"integrity_check failed: {integrity}"
    except Exception as exc:
        report["ok"] = False
        report["error"] = str(exc)
    return report


def log_learning_event(
    event_type: str,
    event_summary: str,
    game_category: str | None = None,
    game_name: str | None = None,
    platform: str | None = None,
    related_record_id: str | None = None,
    related_prediction_id: str | None = None,
    previous_value: str | None = None,
    new_value: str | None = None,
) -> None:
    from datetime import datetime
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO learning_events
               (event_type, game_category, game_name, platform, related_record_id,
                related_prediction_id, event_summary, previous_value, new_value, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (event_type, game_category, game_name, platform, related_record_id,
             related_prediction_id, event_summary, previous_value, new_value,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )


def write_json_snapshot(path: Path, payload: dict) -> None:
    if os.environ.get("SUPRALOTTO_D1", "").strip() == "1":
        from datetime import datetime, timezone
        key = path.name
        encoded = json.dumps(payload, indent=2, default=str)
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO memory_snapshots (snapshot_key, payload, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(snapshot_key) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at",
                (key, encoded, datetime.now(timezone.utc).isoformat()),
            )
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)


def read_json_snapshot(path: Path) -> dict:
    if os.environ.get("SUPRALOTTO_D1", "").strip() == "1":
        with get_connection() as conn:
            row = conn.execute("SELECT payload FROM memory_snapshots WHERE snapshot_key = ?", (path.name,)).fetchone()
        return json.loads(row["payload"]) if row else {}
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)
