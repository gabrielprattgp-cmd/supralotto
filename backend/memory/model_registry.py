"""
model_registry.py

Tracks versions of the Intelligent Pick engine itself (not individual
strategies — see strategy_performance for that). Every configuration
change or statistically meaningful update should register a new version
row so results can always be traced back to "which engine produced this
pick."
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional

from .database import get_connection
from .config import get_config


def register_model_version(
    engine_name: str,
    version: str,
    training_data_start: Optional[str] = None,
    training_data_end: Optional[str] = None,
    records_analyzed: int = 0,
    notes: str = "",
) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        cur = conn.execute(
            """INSERT INTO model_versions
               (engine_name, version, configuration_json, training_data_start, training_data_end,
                records_analyzed, created_at, status, notes)
               VALUES (?,?,?,?,?,?,?, 'Active', ?)""",
            (engine_name, version, json.dumps(get_config()), training_data_start, training_data_end,
             records_analyzed, now, notes),
        )
        return cur.lastrowid


def get_active_model_version(engine_name: str = "SupraLotto-IntelligentPick") -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM model_versions WHERE engine_name = ? AND status = 'Active' ORDER BY created_at DESC LIMIT 1",
            (engine_name,),
        ).fetchone()
    return dict(row) if row else None


def list_model_versions() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM model_versions ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]
