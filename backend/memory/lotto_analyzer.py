"""
lotto_analyzer.py

Pattern Analyzer for Lotto. Reads lotto_result_memory (per game_name,
completely independent of other games — 6/42 stats never mix with 6/58),
computes number-level and combination-level statistics across multiple
rolling windows, and stores results in lotto_number_statistics /
lotto_combination_statistics.

All figures here are historical observations only. Nothing in this module
implies future outcomes are more or less likely.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import feature_engineering as fe
from .database import get_connection, log_learning_event
from .config import get_config

# Ball-range games only (digit games like 2D/3D/4D/6D Lotto don't have a
# "number pool" in the same sense, so number-level hot/cold stats are
# skipped for them; combination-level stats still apply to all games).
GAME_NUMBER_RANGE: dict[str, int] = {
    "6-42": 42, "6-45": 45, "6-49": 49, "6-55": 55, "6-58": 58,
    "Grand Lotto": 55, "Ultra Lotto": 58, "Super Lotto": 49, "Mega Lotto": 45,
}

ROLLING_WINDOWS = [10, 20, 30, 50, 100]


def _fetch_draws(conn, game_name: str) -> list[dict[str, Any]]:
    """Active, non-excluded draws for one game, newest first."""
    cfg = get_config()
    min_quality = cfg["minimum_data_quality_score"] if cfg.get("exclude_low_quality_records", True) else 0
    rows = conn.execute(
        """SELECT * FROM lotto_result_memory
           WHERE game_name = ? AND is_active = 1 AND data_quality_score >= ?
           ORDER BY draw_date DESC""",
        (game_name, min_quality),
    ).fetchall()
    return [dict(r) for r in rows]


def rebuild_lotto_statistics(game_name: str) -> dict[str, Any]:
    """Recompute lotto_number_statistics + lotto_combination_statistics for one game from scratch."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        draws = _fetch_draws(conn, game_name)
        conn.execute("DELETE FROM lotto_number_statistics WHERE game_name = ?", (game_name,))
        conn.execute("DELETE FROM lotto_combination_statistics WHERE game_name = ?", (game_name,))

        if not draws:
            return {"game_name": game_name, "draws_analyzed": 0}

        draw_numbers: list[list[int]] = [fe.parse_numbers(d["winning_combination"]) for d in draws]
        draw_dates: list[str] = [d["draw_date"] for d in draws]

        max_number = GAME_NUMBER_RANGE.get(game_name)
        if max_number:
            _rebuild_number_stats(conn, game_name, draw_numbers, draw_dates, max_number, now)

        _rebuild_combination_stats(conn, game_name, draw_numbers, draw_dates, max_number, now)

    log_learning_event(
        "statistics_rebuild", f"Rebuilt Lotto statistics for {game_name} ({len(draws)} draws).",
        game_category="lotto", game_name=game_name,
    )
    return {"game_name": game_name, "draws_analyzed": len(draws)}


def _rebuild_number_stats(conn, game_name, draw_numbers, draw_dates, max_number, now) -> None:
    total_draws = len(draw_numbers)
    for n in range(1, max_number + 1):
        appearances = [i for i, nums in enumerate(draw_numbers) if n in nums]  # index 0 = most recent
        total = len(appearances)
        appearance_rate = fe.safe_div(total, total_draws) * 100
        last_seen_idx = appearances[0] if appearances else None
        last_appearance_date = draw_dates[last_seen_idx] if last_seen_idx is not None else None
        draws_since_last_seen = last_seen_idx if last_seen_idx is not None else total_draws

        gaps = [b - a for a, b in zip(appearances, appearances[1:])] if len(appearances) > 1 else []
        avg_gap = fe.safe_div(sum(gaps), len(gaps)) if gaps else 0
        min_gap = min(gaps) if gaps else 0
        max_gap = max(gaps) if gaps else 0

        recent = {w: sum(1 for i in appearances if i < w) for w in ROLLING_WINDOWS}

        # Hot score: weighted recent frequency (recent windows count more).
        hot_score = round(
            recent[10] * 4 + recent[30] * 2 + recent[100] * 1, 2
        )
        # Cold score: inverse of hot (more weight to long absence).
        cold_score = round(draws_since_last_seen * 1.0, 2)
        # Trend score: recent_10 rate vs overall rate (positive = trending up).
        overall_rate_10 = fe.safe_div(total, total_draws) * 10
        trend_score = round(recent[10] - overall_rate_10, 2)

        conn.execute(
            """INSERT INTO lotto_number_statistics
               (game_name, number_value, total_appearances, appearance_rate, last_appearance_date,
                draws_since_last_seen, average_gap, minimum_gap, maximum_gap,
                recent_10_frequency, recent_30_frequency, recent_50_frequency, recent_100_frequency,
                hot_score, cold_score, trend_score, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(game_name, number_value) DO UPDATE SET
                 total_appearances=excluded.total_appearances, appearance_rate=excluded.appearance_rate,
                 last_appearance_date=excluded.last_appearance_date, draws_since_last_seen=excluded.draws_since_last_seen,
                 average_gap=excluded.average_gap, minimum_gap=excluded.minimum_gap, maximum_gap=excluded.maximum_gap,
                 recent_10_frequency=excluded.recent_10_frequency, recent_30_frequency=excluded.recent_30_frequency,
                 recent_50_frequency=excluded.recent_50_frequency, recent_100_frequency=excluded.recent_100_frequency,
                 hot_score=excluded.hot_score, cold_score=excluded.cold_score, trend_score=excluded.trend_score,
                 updated_at=excluded.updated_at""",
            (game_name, n, total, round(appearance_rate, 2), last_appearance_date, draws_since_last_seen,
             round(avg_gap, 2), min_gap, max_gap, recent[10], recent[30], recent[50], recent[100],
             hot_score, cold_score, trend_score, now),
        )


def _bump_combo(conn, game_name, combo_type, value, seen_recent, date, now, agg: dict) -> None:
    key = (combo_type, value)
    entry = agg.setdefault(key, {"count": 0, "recent": 0, "last_seen": date, "gaps": [], "last_idx": None})
    entry["count"] += 1
    if seen_recent:
        entry["recent"] += 1


def _rebuild_combination_stats(conn, game_name, draw_numbers, draw_dates, max_number, now) -> None:
    agg: dict[tuple[str, str], dict] = {}
    total_draws = len(draw_numbers)

    for idx, nums in enumerate(draw_numbers):
        if not nums:
            continue
        date = draw_dates[idx]
        recent10 = idx < 10

        _bump_combo(conn, game_name, "Odd Even Ratio", fe.odd_even_ratio(nums), recent10, date, now, agg)
        if max_number:
            _bump_combo(conn, game_name, "Low High Ratio", fe.low_high_ratio(nums, max_number), recent10, date, now, agg)
        _bump_combo(conn, game_name, "Sum Range", str((fe.combination_sum(nums) // 20) * 20), recent10, date, now, agg)
        _bump_combo(conn, game_name, "Consecutive Numbers", str(fe.consecutive_count(nums)), recent10, date, now, agg)
        _bump_combo(conn, game_name, "Prime Number Count", str(fe.prime_count(nums)), recent10, date, now, agg)
        _bump_combo(conn, game_name, "Multiple Count", str(fe.multiple_count(nums, 5)), recent10, date, now, agg)

        if len(nums) >= 2:
            for pair in fe.all_pairs(nums):
                _bump_combo(conn, game_name, "Number Pairs", f"{pair[0]}-{pair[1]}", recent10, date, now, agg)
        if len(nums) >= 3:
            for trip in fe.all_triplets(nums):
                _bump_combo(conn, game_name, "Number Triplets", f"{trip[0]}-{trip[1]}-{trip[2]}", recent10, date, now, agg)

        # Repeated numbers from previous draw
        if idx + 1 < len(draw_numbers):
            prev = set(draw_numbers[idx + 1])
            repeated = len(set(nums) & prev)
            _bump_combo(conn, game_name, "Repeated Numbers", str(repeated), recent10, date, now, agg)

    for (combo_type, value), stats in agg.items():
        trend_score = round(fe.safe_div(stats["recent"], min(10, total_draws)) * 100 - fe.safe_div(stats["count"], total_draws) * 100, 2)
        conn.execute(
            """INSERT INTO lotto_combination_statistics
               (game_name, combination_type, combination_value, occurrence_count, recent_occurrence_count,
                average_gap, last_seen_date, trend_score, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(game_name, combination_type, combination_value) DO UPDATE SET
                 occurrence_count=excluded.occurrence_count, recent_occurrence_count=excluded.recent_occurrence_count,
                 last_seen_date=excluded.last_seen_date, trend_score=excluded.trend_score, updated_at=excluded.updated_at""",
            (game_name, combo_type, value, stats["count"], stats["recent"], 0, stats["last_seen"], trend_score, now),
        )


def analyze_lotto_patterns(game_name: str, rolling_window: int | None = None) -> dict[str, Any]:
    """
    Read back the current pattern snapshot for a game (does not recompute —
    call rebuild_lotto_statistics first or rely on the synchronizer to keep
    it fresh). Returns hot/cold/overdue numbers, pair leaders, and ratio
    distributions, all clearly labeled as historical observations.
    """
    with get_connection() as conn:
        number_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM lotto_number_statistics WHERE game_name = ? ORDER BY hot_score DESC", (game_name,)
        ).fetchall()]
        combo_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM lotto_combination_statistics WHERE game_name = ? ORDER BY occurrence_count DESC", (game_name,)
        ).fetchall()]

    hot = number_rows[:10]
    cold = sorted(number_rows, key=lambda r: r["cold_score"], reverse=True)[:10]
    overdue = sorted(number_rows, key=lambda r: r["draws_since_last_seen"], reverse=True)[:10]

    by_type: dict[str, list[dict]] = {}
    for row in combo_rows:
        by_type.setdefault(row["combination_type"], []).append(row)

    return {
        "game_name": game_name,
        "total_numbers_tracked": len(number_rows),
        "hot_numbers": hot,
        "cold_numbers": cold,
        "overdue_numbers": overdue,
        "pattern_categories": {k: v[:10] for k, v in by_type.items()},
        "disclaimer": (
            "These are historical frequency and pattern observations only. "
            "Random games cannot be predicted with certainty, and no result "
            "or winning outcome is guaranteed."
        ),
    }
