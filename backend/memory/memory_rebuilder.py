"""
memory_rebuilder.py

Full "Rebuild Memory" operation:
  1. Back up existing memory.db.
  2. Clear only calculated/derived tables (lotto_number_statistics,
     lotto_combination_statistics, color_game_sequence_statistics,
     strategy_performance) — never the source result tables or
     prediction_memory.
  3. Re-sync any Excel rows not yet in memory.
  4. Recalculate patterns for every tracked Lotto game and every
     Color Game platform+game pair.
  5. Re-evaluate strategy performance from existing evaluated predictions.
  6. Produce a validation report.

Source Excel records and historical predictions are never deleted by this
operation — only statistics/derived scores are recalculated.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .database import get_connection, validate_memory_integrity, log_learning_event
from .backup_manager import create_memory_backup
from .synchronizer import sync_excel_results_to_memory
from .lotto_analyzer import rebuild_lotto_statistics
from .color_game_analyzer import rebuild_color_game_statistics
from .performance_tracker import update_strategy_performance
from .config import get_config


def rebuild_memory() -> dict[str, Any]:
    cfg = get_config()
    backup_path = None
    if cfg.get("create_backup_before_rebuild", True):
        backup_path = create_memory_backup()

    sync_summary = sync_excel_results_to_memory()

    with get_connection() as conn:
        conn.execute("DELETE FROM lotto_number_statistics")
        conn.execute("DELETE FROM lotto_combination_statistics")
        conn.execute("DELETE FROM color_game_sequence_statistics")

        lotto_games = [r["game_name"] for r in conn.execute(
            "SELECT DISTINCT game_name FROM lotto_result_memory WHERE is_active = 1"
        ).fetchall()]
        color_pairs = [(r["platform"], r["game_name"]) for r in conn.execute(
            "SELECT DISTINCT platform, game_name FROM color_game_result_memory WHERE is_active = 1"
        ).fetchall()]
        strategies = [(r["strategy_id"], r["strategy_version"], r["game_category"], r["game_name"], r["platform"])
                      for r in conn.execute("SELECT * FROM strategy_performance").fetchall()]

    lotto_rebuilt = [rebuild_lotto_statistics(g) for g in lotto_games]
    color_rebuilt = [rebuild_color_game_statistics(p, g) for p, g in color_pairs]

    for strategy_id, version, category, game_name, platform in strategies:
        update_strategy_performance(strategy_id, version, category, game_name, platform)

    validation_report = validate_memory_integrity()

    log_learning_event(
        "memory_rebuild",
        f"Full memory rebuild: {len(lotto_rebuilt)} Lotto game(s), {len(color_rebuilt)} Color Game pair(s).",
    )

    return {
        "backup_created": backup_path,
        "sync_summary": sync_summary,
        "lotto_games_rebuilt": lotto_rebuilt,
        "color_game_pairs_rebuilt": color_rebuilt,
        "strategies_recalculated": len(strategies),
        "validation_report": validation_report,
        "completed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
