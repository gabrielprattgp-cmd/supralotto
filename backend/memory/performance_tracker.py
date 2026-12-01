"""
performance_tracker.py

Maintains strategy_performance: one row per strategy_id, recalculated
every time a prediction using that strategy gets evaluated. Tracks
rolling 10/30/100 accuracy in addition to lifetime accuracy, and derives a
simple reliability_level label. profit/loss is intentionally never
computed here (config-gated, off by default, per spec).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from .database import get_connection, log_learning_event

RELIABILITY_THRESHOLDS = [
    (0, "Unproven"),
    (10, "Emerging"),
    (30, "Developing"),
    (100, "Established"),
]


def _reliability_level(total_predictions: int) -> str:
    level = "Unproven"
    for threshold, label in RELIABILITY_THRESHOLDS:
        if total_predictions >= threshold:
            level = label
    return level


def _strategy_display_name(strategy_id: str) -> str:
    return strategy_id.replace("_", " ").replace("v1", "v1").title()


def update_strategy_performance(
    strategy_id: str,
    strategy_version: str,
    game_category: str,
    game_name: Optional[str],
    platform: Optional[str],
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        evaluated = [dict(r) for r in conn.execute(
            """SELECT result_status, match_count FROM prediction_memory
               WHERE strategy_id = ? AND result_status != 'Pending'
               ORDER BY generated_at DESC""",
            (strategy_id,),
        ).fetchall()]
        pending_count = conn.execute(
            "SELECT COUNT(*) c FROM prediction_memory WHERE strategy_id = ? AND result_status = 'Pending'",
            (strategy_id,),
        ).fetchone()["c"]

        total = len(evaluated)
        correct = sum(1 for e in evaluated if e["result_status"] == "Correct")
        incorrect = sum(1 for e in evaluated if e["result_status"] == "Incorrect")
        partial = sum(1 for e in evaluated if e["result_status"] == "Partial Match")

        def accuracy(subset: list[dict]) -> float:
            if not subset:
                return 0.0
            hits = sum(1 for e in subset if e["result_status"] in ("Correct", "Partial Match"))
            return round(hits / len(subset) * 100, 2)

        accuracy_rate = accuracy(evaluated)
        rolling_10 = accuracy(evaluated[:10])
        rolling_30 = accuracy(evaluated[:30])
        rolling_100 = accuracy(evaluated[:100])
        avg_match = round(sum(e.get("match_count") or 0 for e in evaluated) / total, 2) if total else 0.0

        # Performance score blends lifetime + recent accuracy + sample size confidence,
        # used as the strategy's ensemble weight in intelligent_pick_engine.py.
        performance_score = round((accuracy_rate * 0.4 + rolling_10 * 0.3 + rolling_30 * 0.3) * min(total / 20, 1.0) + 5, 2)
        reliability = _reliability_level(total)

        conn.execute(
            """INSERT INTO strategy_performance
               (strategy_id, strategy_name, game_category, game_name, platform, strategy_version,
                total_predictions, correct_predictions, incorrect_predictions, partial_matches,
                pending_predictions, accuracy_rate, rolling_10_accuracy, rolling_30_accuracy,
                rolling_100_accuracy, average_match_count, performance_score, reliability_level,
                last_used_at, last_evaluated_at, status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'Active')
               ON CONFLICT(strategy_id) DO UPDATE SET
                 total_predictions=excluded.total_predictions, correct_predictions=excluded.correct_predictions,
                 incorrect_predictions=excluded.incorrect_predictions, partial_matches=excluded.partial_matches,
                 pending_predictions=excluded.pending_predictions, accuracy_rate=excluded.accuracy_rate,
                 rolling_10_accuracy=excluded.rolling_10_accuracy, rolling_30_accuracy=excluded.rolling_30_accuracy,
                 rolling_100_accuracy=excluded.rolling_100_accuracy, average_match_count=excluded.average_match_count,
                 performance_score=excluded.performance_score, reliability_level=excluded.reliability_level,
                 last_evaluated_at=excluded.last_evaluated_at""",
            (strategy_id, _strategy_display_name(strategy_id), game_category, game_name, platform, strategy_version,
             total, correct, incorrect, partial, pending_count, accuracy_rate, rolling_10, rolling_30,
             rolling_100, avg_match, performance_score, reliability, now, now),
        )

    log_learning_event(
        "strategy_performance_updated",
        f"{strategy_id}: accuracy_rate={accuracy_rate}%, performance_score={performance_score}",
        game_category=game_category, game_name=game_name, platform=platform,
    )
