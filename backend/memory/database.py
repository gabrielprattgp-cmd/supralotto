"""
database.py

Connection management for the local SQLite memory container
(storage/memory/memory.db). Local, free, file-based — no cloud DB.
"""

from __future__ import annotations

import json
import logging
import sqlite3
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

for _d in (MEMORY_DIR, MEMORY_BACKUP_DIR):
    _d.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("supralotto.memory")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    fh = logging.FileHandler(MEMORY_DIR / "memory.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    logger.addHandler(sh)


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    """Context-managed SQLite connection with row factory + FK support."""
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
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)


def read_json_snapshot(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)
