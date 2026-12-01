"""
backup_manager.py (memory)

Backs up the SQLite memory database (storage/memory/memory.db) before risky
operations (bulk import, legacy migration, full rebuild, strategy config
changes, model upgrades, restoration) and produces a portable JSON memory
snapshot (active strategies, current weights, pattern summaries, rolling
performance metrics, model version, last sync date).
"""

from __future__ import annotations

import shutil
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from .database import (
    MEMORY_DB, MEMORY_BACKUP_DIR, get_connection, write_json_snapshot, MEMORY_DIR,
)


def create_memory_backup() -> str | None:
    """Timestamped copy of memory.db, e.g. memory_backup_2026-07-14_201500.db."""
    if os.environ.get("SUPRALOTTO_D1", "").strip() == "1":
        # D1 is managed remotely; a local file copy would be empty and misleading.
        return None
    if not MEMORY_DB.exists():
        return None
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    backup_path = MEMORY_BACKUP_DIR / f"memory_backup_{ts}.db"
    shutil.copy2(MEMORY_DB, backup_path)
    return str(backup_path)


def list_memory_backups() -> list[dict[str, Any]]:
    if os.environ.get("SUPRALOTTO_D1", "").strip() == "1":
        return []
    files = sorted(MEMORY_BACKUP_DIR.glob("memory_backup_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [
        {"filename": f.name, "path": str(f), "size_bytes": f.stat().st_size,
         "created": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")}
        for f in files
    ]


def restore_memory_backup(filename: str, confirm: bool = False) -> str:
    if os.environ.get("SUPRALOTTO_D1", "").strip() == "1":
        raise RuntimeError("Local SQLite backup restore is unavailable in Cloudflare D1 mode.")
    if not confirm:
        raise ValueError("Restore requires explicit confirmation (confirm=True).")
    backup_path = MEMORY_BACKUP_DIR / filename
    if not backup_path.exists():
        raise FileNotFoundError(f"Memory backup not found: {filename}")
    if MEMORY_DB.exists():
        create_memory_backup()  # safety net before overwrite
    shutil.copy2(backup_path, MEMORY_DB)
    return str(MEMORY_DB)


def create_memory_snapshot() -> dict[str, Any]:
    """Write a portable JSON snapshot of current memory state to intelligent-pick-adjacent files."""
    from .database import STRATEGY_PERF_JSON, LOTTO_PATTERN_JSON, COLOR_PATTERN_JSON, MODEL_VERSIONS_JSON

    with get_connection() as conn:
        strategies = [dict(r) for r in conn.execute("SELECT * FROM strategy_performance").fetchall()]
        lotto_games = [r["game_name"] for r in conn.execute(
            "SELECT DISTINCT game_name FROM lotto_result_memory"
        ).fetchall()]
        color_pairs = [dict(r) for r in conn.execute(
            "SELECT DISTINCT platform, game_name FROM color_game_result_memory"
        ).fetchall()]
        model_versions = [dict(r) for r in conn.execute(
            "SELECT * FROM model_versions ORDER BY created_at DESC LIMIT 5"
        ).fetchall()]
        last_sync = conn.execute(
            "SELECT source_file, last_synced_at FROM sync_checkpoints"
        ).fetchall()

    snapshot = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "active_strategies": strategies,
        "lotto_games_tracked": lotto_games,
        "color_game_platform_game_pairs": color_pairs,
        "model_versions": model_versions,
        "last_synchronization": [dict(r) for r in last_sync],
    }

    write_json_snapshot(STRATEGY_PERF_JSON, {"strategies": strategies, "generated_at": snapshot["generated_at"]})
    write_json_snapshot(MODEL_VERSIONS_JSON, {"versions": model_versions, "generated_at": snapshot["generated_at"]})
    return snapshot
