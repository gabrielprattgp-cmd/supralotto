"""
color_game_analyzer.py

Pattern Analyzer for Color Games — always scoped to one platform + one
game_name at a time. Different platforms/games are never mixed unless the
administrator explicitly enables cross-platform analysis
(config['enable_cross_platform_analysis']).

Tracks color/number/big-small/odd-even frequency, current & historical
streaks, and sequence -> successor transition probabilities (e.g. what
historically followed Red -> Green -> Red). These are historical
observations only and never a guarantee of the next result.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .database import get_connection, log_learning_event
from .config import get_config

ROLLING_WINDOWS = [10, 20, 30, 50, 100]


def _fetch_rounds(conn, platform: str, game_name: str) -> list[dict[str, Any]]:
    cfg = get_config()
    min_quality = cfg["minimum_data_quality_score"] if cfg.get("exclude_low_quality_records", True) else 0
    rows = conn.execute(
        """SELECT * FROM color_game_result_memory
           WHERE platform = ? AND game_name = ? AND is_active = 1 AND data_quality_score >= ?
           ORDER BY result_date DESC, memory_id DESC""",
        (platform, game_name, min_quality),
    ).fetchall()
    return [dict(r) for r in rows]


def rebuild_color_game_statistics(platform: str, game_name: str) -> dict[str, Any]:
    """Recompute color_game_sequence_statistics (transition probabilities) for one platform+game."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        rounds = _fetch_rounds(conn, platform, game_name)
        conn.execute(
            "DELETE FROM color_game_sequence_statistics WHERE platform = ? AND game_name = ?",
            (platform, game_name),
        )
        if not rounds:
            return {"platform": platform, "game_name": game_name, "rounds_analyzed": 0}

        # oldest-first for sequence walking
        chrono = list(reversed(rounds))
        colors = [r["winning_color"] for r in chrono if r["winning_color"]]
        big_small = [r["big_small_result"] for r in chrono if r["big_small_result"]]
        odd_even = [r["odd_even_result"] for r in chrono if r["odd_even_result"]]

        _rebuild_transitions(conn, platform, game_name, "Color Sequence", colors, now)
        _rebuild_transitions(conn, platform, game_name, "Big Small Sequence", big_small, now)
        _rebuild_transitions(conn, platform, game_name, "Odd Even Sequence", odd_even, now)

    log_learning_event(
        "statistics_rebuild",
        f"Rebuilt Color Game statistics for {platform}/{game_name} ({len(rounds)} rounds).",
        game_category="color_game", game_name=game_name, platform=platform,
    )
    return {"platform": platform, "game_name": game_name, "rounds_analyzed": len(rounds)}


def _rebuild_transitions(conn, platform, game_name, pattern_type, series, now, seq_len: int = 2) -> None:
    """For each window of `seq_len` consecutive results, record what followed it."""
    if len(series) <= seq_len:
        return
    agg: dict[tuple[str, str], dict] = {}
    for i in range(len(series) - seq_len):
        seq = " -> ".join(series[i:i + seq_len])
        successor = series[i + seq_len]
        key = (seq, successor)
        entry = agg.setdefault(key, {"count": 0, "last_seen": None})
        entry["count"] += 1
        entry["last_seen"] = now

    # total occurrences per sequence (regardless of successor), for probability calc
    seq_totals: dict[str, int] = {}
    for (seq, _), stats in agg.items():
        seq_totals[seq] = seq_totals.get(seq, 0) + stats["count"]

    for (seq, successor), stats in agg.items():
        probability = round(stats["count"] / seq_totals[seq], 4) if seq_totals[seq] else 0
        conn.execute(
            """INSERT INTO color_game_sequence_statistics
               (platform, game_name, pattern_type, sequence_value, sequence_length,
                occurrence_count, successor_result, successor_count, estimated_probability,
                last_seen_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(platform, game_name, pattern_type, sequence_value, successor_result) DO UPDATE SET
                 occurrence_count=excluded.occurrence_count, successor_count=excluded.successor_count,
                 estimated_probability=excluded.estimated_probability, last_seen_at=excluded.last_seen_at,
                 updated_at=excluded.updated_at""",
            (platform, game_name, pattern_type, seq, seq_len, seq_totals[seq], successor,
             stats["count"], probability, stats["last_seen"], now),
        )


def _current_streak(series_newest_first: list[str]) -> tuple[str | None, int]:
    if not series_newest_first:
        return None, 0
    value = series_newest_first[0]
    streak = 1
    for v in series_newest_first[1:]:
        if v == value:
            streak += 1
        else:
            break
    return value, streak


def _max_streak(series_newest_first: list[str]) -> int:
    best = cur = 0
    prev = None
    for v in reversed(series_newest_first):
        if v == prev:
            cur += 1
        else:
            cur = 1
        best = max(best, cur)
        prev = v
    return best


def analyze_color_game_patterns(platform: str, game_name: str) -> dict[str, Any]:
    """Read back frequency, streaks, and transition patterns for one platform+game."""
    with get_connection() as conn:
        rounds = _fetch_rounds(conn, platform, game_name)
        seq_rows = [dict(r) for r in conn.execute(
            """SELECT * FROM color_game_sequence_statistics
               WHERE platform = ? AND game_name = ? ORDER BY estimated_probability DESC""",
            (platform, game_name),
        ).fetchall()]

    colors = [r["winning_color"] for r in rounds if r["winning_color"]]
    color_freq: dict[str, int] = {}
    for c in colors:
        color_freq[c] = color_freq.get(c, 0) + 1

    big_small = [r["big_small_result"] for r in rounds if r["big_small_result"]]
    bs_freq: dict[str, int] = {}
    for b in big_small:
        bs_freq[b] = bs_freq.get(b, 0) + 1

    odd_even = [r["odd_even_result"] for r in rounds if r["odd_even_result"]]
    oe_freq: dict[str, int] = {}
    for o in odd_even:
        oe_freq[o] = oe_freq.get(o, 0) + 1

    current_color, current_color_streak = _current_streak(colors)
    max_color_streak = _max_streak(colors)

    by_type: dict[str, list[dict]] = {}
    for row in seq_rows:
        by_type.setdefault(row["pattern_type"], []).append(row)

    return {
        "platform": platform,
        "game_name": game_name,
        "rounds_analyzed": len(rounds),
        "color_frequency": color_freq,
        "big_small_frequency": bs_freq,
        "odd_even_frequency": oe_freq,
        "current_streak": {"value": current_color, "length": current_color_streak},
        "max_historical_streak": max_color_streak,
        "sequence_patterns": {k: v[:10] for k, v in by_type.items()},
        "disclaimer": (
            "These are historical frequency and sequence observations only. "
            "Random games cannot be predicted with certainty, and no result "
            "or winning outcome is guaranteed."
        ),
    }
