"""
prediction_evaluator.py

Prediction Evaluation Loop: after new official results land in memory
(via the synchronizer), find Pending predictions for that game/platform
whose target draw/round has since occurred, compare predicted vs actual,
and record the outcome.

Critically: the original prediction row (predicted_values,
confidence_score, generated_at, strategy_id) is NEVER modified — only
actual_values, result_status, match_count, evaluation_score are filled in.
This prevents hindsight bias in the historical record.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .database import get_connection, log_learning_event
from .performance_tracker import update_strategy_performance
from . import feature_engineering as fe

VALID_STATUSES = {"Correct", "Incorrect", "Partial Match", "Cancelled", "Unable to Evaluate", "Pending"}


def _next_lotto_result_after(conn, game_name: str, generated_at: str) -> dict | None:
    row = conn.execute(
        """SELECT * FROM lotto_result_memory
           WHERE game_name = ? AND is_active = 1 AND imported_at >= ?
           ORDER BY draw_date ASC LIMIT 1""",
        (game_name, generated_at),
    ).fetchone()
    return dict(row) if row else None


def _next_color_result_after(conn, platform: str, game_name: str, generated_at: str) -> dict | None:
    row = conn.execute(
        """SELECT * FROM color_game_result_memory
           WHERE platform = ? AND game_name = ? AND is_active = 1 AND imported_at >= ?
           ORDER BY memory_id ASC LIMIT 1""",
        (platform, game_name, generated_at),
    ).fetchone()
    return dict(row) if row else None


def _evaluate_lotto(predicted: list[int], actual_row: dict) -> tuple[str, int, float]:
    actual_numbers = fe.parse_numbers(actual_row.get("winning_combination", ""))
    match_count = len(set(predicted) & set(actual_numbers))
    total = len(predicted) or 1
    if match_count == total:
        status = "Correct"
    elif match_count > 0:
        status = "Partial Match"
    else:
        status = "Incorrect"
    evaluation_score = round(match_count / total, 3)
    return status, match_count, evaluation_score


def _evaluate_color_game(predicted: dict, actual_row: dict) -> tuple[str, int, float]:
    predicted_color = (predicted or {}).get("color")
    actual_color = actual_row.get("winning_color")
    if not predicted_color or not actual_color:
        return "Unable to Evaluate", 0, 0.0
    match = predicted_color.strip().lower() == str(actual_color).strip().lower()
    return ("Correct" if match else "Incorrect"), (1 if match else 0), (1.0 if match else 0.0)


def evaluate_pending_predictions() -> dict[str, Any]:
    """Evaluate every Pending prediction that now has a matching official result available."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    evaluated, unable = 0, 0

    with get_connection() as conn:
        pending = [dict(r) for r in conn.execute(
            "SELECT * FROM prediction_memory WHERE result_status = 'Pending'"
        ).fetchall()]

        for pred in pending:
            predicted_values = json.loads(pred["predicted_values"])
            actual_row = None

            if pred["prediction_type"] == "lotto":
                actual_row = _next_lotto_result_after(conn, pred["game_name"], pred["generated_at"])
                if actual_row:
                    status, match_count, score = _evaluate_lotto(predicted_values, actual_row)
                    actual_values = fe.parse_numbers(actual_row.get("winning_combination", ""))
            else:
                actual_row = _next_color_result_after(conn, pred["platform"], pred["game_name"], pred["generated_at"])
                if actual_row:
                    status, match_count, score = _evaluate_color_game(predicted_values, actual_row)
                    actual_values = {"color": actual_row.get("winning_color")}

            if not actual_row:
                unable += 1
                continue

            conn.execute(
                """UPDATE prediction_memory
                   SET actual_values = ?, result_status = ?, match_count = ?, evaluation_score = ?
                   WHERE prediction_id = ?""",
                (json.dumps(actual_values), status, match_count, score, pred["prediction_id"]),
            )
            evaluated += 1

            log_learning_event(
                "prediction_evaluated",
                f"Prediction {pred['prediction_id']} ({pred['strategy_id']}) evaluated as {status}.",
                game_category=pred["prediction_type"], game_name=pred["game_name"], platform=pred["platform"],
                related_prediction_id=pred["prediction_id"], previous_value="Pending", new_value=status,
            )

            update_strategy_performance(pred["strategy_id"], pred["strategy_version"],
                                         pred["prediction_type"], pred["game_name"], pred["platform"])

    return {"evaluated": evaluated, "unable_to_evaluate_yet": unable, "checked_at": now}


def cancel_prediction(prediction_id: str, reason: str = "") -> bool:
    """Manually mark a prediction Cancelled (e.g. game was voided) without deleting it."""
    with get_connection() as conn:
        cur = conn.execute(
            "UPDATE prediction_memory SET result_status = 'Cancelled', notes = notes || ? WHERE prediction_id = ? AND result_status = 'Pending'",
            (f" | Cancelled: {reason}", prediction_id),
        )
        updated = cur.rowcount > 0
    if updated:
        log_learning_event("prediction_cancelled", f"Prediction {prediction_id} cancelled: {reason}",
                            related_prediction_id=prediction_id, new_value="Cancelled")
    return updated
