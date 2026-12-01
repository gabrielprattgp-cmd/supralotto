"""
intelligent_pick_engine.py

Combines multiple independent strategies (see strategy_engine.py) into a
single "Intelligent Pick", using each strategy's historical
strategy_performance.performance_score as its ensemble weight. Every pick
generated is stored in prediction_memory (status "Pending") and appended to
intelligent_pick_history.json — including picks that later lose, so
performance tracking stays honest.

DISCLAIMER (always attached to every pick):
"Intelligent Picks are generated from historical frequency, statistical
trends, and past prediction performance. Random games cannot be predicted
with certainty, and no result or winning outcome is guaranteed."
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from . import strategy_engine as se
from .lotto_analyzer import analyze_lotto_patterns, GAME_NUMBER_RANGE
from .color_game_analyzer import analyze_color_game_patterns
from .config import get_config
from .database import get_connection, log_learning_event, PICK_HISTORY_JSON, read_json_snapshot, write_json_snapshot

DISCLAIMER = (
    "Intelligent Picks are generated from historical frequency, statistical "
    "trends, and past prediction performance. Random games cannot be "
    "predicted with certainty, and no result or winning outcome is guaranteed."
)

MODEL_ENGINE_NAME = "SupraLotto-IntelligentPick"
MODEL_VERSION = "1.0"


def _strategy_weight(conn, strategy_id: str) -> float:
    row = conn.execute(
        "SELECT performance_score FROM strategy_performance WHERE strategy_id = ?", (strategy_id,)
    ).fetchone()
    if row and row["performance_score"]:
        return max(row["performance_score"], 1.0)
    return 10.0  # neutral starting weight for an unproven/new strategy


def _record_prediction(
    prediction_type: str,
    platform: str | None,
    game_name: str,
    target: str | None,
    predicted_values: Any,
    strategy_id: str,
    strategy_version: str,
    confidence_score: float,
    notes: str,
) -> str:
    prediction_id = f"PRD-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO prediction_memory
               (prediction_id, prediction_type, platform, game_name, target_draw_or_round,
                generated_at, predicted_values, strategy_id, strategy_version, confidence_score,
                result_status, notes)
               VALUES (?,?,?,?,?,?,?,?,?,?, 'Pending', ?)""",
            (prediction_id, prediction_type, platform, game_name, target, now,
             json.dumps(predicted_values), strategy_id, strategy_version, confidence_score, notes),
        )
    return prediction_id


def _append_pick_history(entry: dict) -> None:
    history = read_json_snapshot(PICK_HISTORY_JSON)
    picks = history.get("picks", [])
    picks.append(entry)
    write_json_snapshot(PICK_HISTORY_JSON, {"picks": picks, "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


def generate_lotto_intelligent_pick(
    game_name: str,
    pick_count: int = 1,
    mode: str = "balanced",
    excluded_strategies: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Generate `pick_count` Intelligent Pick(s) for a Lotto game.
    mode: 'conservative' | 'balanced' | 'experimental'
    """
    cfg = get_config()
    if not cfg.get("enable_lotto_intelligent_picks", True):
        raise RuntimeError("Lotto Intelligent Picks are disabled in config/pattern_engine.json")

    mode_key = mode.capitalize()
    strategy_ids = se.LOTTO_STRATEGY_RISK_TIERS.get(mode_key, list(se.LOTTO_STRATEGIES.keys()))
    excluded_strategies = excluded_strategies or []
    strategy_ids = [s for s in strategy_ids if s not in excluded_strategies] or list(se.LOTTO_STRATEGIES.keys())

    pattern = analyze_lotto_patterns(game_name)
    sample_size = pattern.get("total_numbers_tracked", 0)
    if sample_size == 0:
        raise RuntimeError(
            f"No memory data for '{game_name}' yet. Run sync_excel_results_to_memory() and "
            f"rebuild_lotto_statistics('{game_name}') first."
        )

    results = []
    with get_connection() as conn:
        for _ in range(max(pick_count, 1)):
            strategy_outputs = [se.LOTTO_STRATEGIES[sid](pattern, game_name) for sid in strategy_ids]
            weights = {out["strategy_id"]: _strategy_weight(conn, out["strategy_id"]) for out in strategy_outputs}

            vote = Counter()
            for out in strategy_outputs:
                w = weights[out["strategy_id"]]
                for n in out["suggested_pick"]:
                    vote[n] += w

            count = se.LOTTO_PICK_COUNTS.get(game_name, 6)
            final_pick = sorted(n for n, _ in vote.most_common(count))
            max_number = GAME_NUMBER_RANGE.get(game_name)
            if max_number:
                import random as _r
                while len(final_pick) < count:
                    cand = _r.randint(1, max_number)
                    if cand not in final_pick:
                        final_pick.append(cand)
                final_pick = sorted(final_pick)[:count]

            avg_conf = sum(o["confidence_score"] * weights[o["strategy_id"]] for o in strategy_outputs) / max(
                sum(weights.values()), 1
            )
            confidence = round(min(avg_conf, cfg["maximum_displayed_confidence"]), 1)

            strategy_id = "ensemble_" + "_".join(s.split("_v")[0] for s in strategy_ids)[:60]
            prediction_id = _record_prediction(
                "lotto", None, game_name, None, final_pick, strategy_id, MODEL_VERSION, confidence,
                notes=DISCLAIMER,
            )

            result = {
                "prediction_id": prediction_id,
                "pick": final_pick,
                "game": game_name,
                "platform": None,
                "mode": mode_key,
                "strategy_combination": [o["strategy_name"] for o in strategy_outputs],
                "pattern_summary": {
                    "top_hot": [n["number_value"] for n in pattern["hot_numbers"][:5]],
                    "top_overdue": [n["number_value"] for n in pattern["overdue_numbers"][:5]],
                },
                "data_sample_size": sample_size,
                "confidence_score": confidence,
                "risk_label": mode_key,
                "model_version": f"{MODEL_ENGINE_NAME} v{MODEL_VERSION}",
                "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "disclaimer": DISCLAIMER,
            }
            results.append(result)
            _append_pick_history({**result, "prediction_type": "lotto"})

    log_learning_event(
        "intelligent_pick_generated", f"Generated {len(results)} Lotto pick(s) for {game_name} ({mode_key}).",
        game_category="lotto", game_name=game_name,
    )
    return results


def generate_color_game_intelligent_pick(
    platform: str,
    game_name: str,
    mode: str = "balanced",
    excluded_strategies: list[str] | None = None,
) -> dict[str, Any]:
    cfg = get_config()
    if not cfg.get("enable_color_game_intelligent_picks", True):
        raise RuntimeError("Color Game Intelligent Picks are disabled in config/pattern_engine.json")

    mode_key = mode.capitalize()
    strategy_ids = se.COLOR_GAME_STRATEGY_RISK_TIERS.get(mode_key, list(se.COLOR_GAME_STRATEGIES.keys()))
    excluded_strategies = excluded_strategies or []
    strategy_ids = [s for s in strategy_ids if s not in excluded_strategies] or list(se.COLOR_GAME_STRATEGIES.keys())

    pattern = analyze_color_game_patterns(platform, game_name)
    sample_size = pattern.get("rounds_analyzed", 0)
    if sample_size == 0:
        raise RuntimeError(
            f"No memory data for {platform}/{game_name} yet. Run sync_excel_results_to_memory() and "
            f"rebuild_color_game_statistics('{platform}', '{game_name}') first."
        )

    with get_connection() as conn:
        strategy_outputs = [se.COLOR_GAME_STRATEGIES[sid](pattern, platform, game_name) for sid in strategy_ids]
        weights = {out["strategy_id"]: _strategy_weight(conn, out["strategy_id"]) for out in strategy_outputs}

        vote = Counter()
        for out in strategy_outputs:
            color = out["suggested_pick"].get("color")
            if color:
                vote[color] += weights[out["strategy_id"]]

        final_color = vote.most_common(1)[0][0] if vote else None
        avg_conf = sum(o["confidence_score"] * weights[o["strategy_id"]] for o in strategy_outputs) / max(
            sum(weights.values()), 1
        )
        confidence = round(min(avg_conf, cfg["maximum_displayed_confidence"]), 1)

        strategy_id = "ensemble_" + "_".join(s.split("_v")[0] for s in strategy_ids)[:60]
        prediction_id = _record_prediction(
            "color_game", platform, game_name, None, {"color": final_color}, strategy_id, MODEL_VERSION,
            confidence, notes=DISCLAIMER,
        )

    result = {
        "prediction_id": prediction_id,
        "pick": {"color": final_color},
        "game": game_name,
        "platform": platform,
        "mode": mode_key,
        "strategy_combination": [o["strategy_name"] for o in strategy_outputs],
        "pattern_summary": {
            "color_frequency": pattern.get("color_frequency", {}),
            "current_streak": pattern.get("current_streak", {}),
        },
        "data_sample_size": sample_size,
        "confidence_score": confidence,
        "risk_label": mode_key,
        "model_version": f"{MODEL_ENGINE_NAME} v{MODEL_VERSION}",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "disclaimer": DISCLAIMER,
    }
    _append_pick_history({**result, "prediction_type": "color_game"})
    log_learning_event(
        "intelligent_pick_generated", f"Generated Color Game pick for {platform}/{game_name} ({mode_key}).",
        game_category="color_game", game_name=game_name, platform=platform,
    )
    return result
