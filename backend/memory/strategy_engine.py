"""
strategy_engine.py

A set of independent, explainable statistical strategies for Lotto and
Color Games. Each strategy is a small pure function that reads the current
pattern snapshot (from lotto_analyzer / color_game_analyzer) and returns a
StrategyResult dict:

    {
      "strategy_id", "strategy_name", "strategy_version",
      "suggested_pick", "statistical_basis", "confidence_score",
      "data_sample_size", "risk_level", "reasoning_summary"
    }

No strategy claims certainty. Confidence scores are capped by
config['maximum_displayed_confidence'] (default 85) and represent internal
pattern agreement, not a true probability of winning.

Legacy note: SupraLotto's original index.html contains client-side JS
(getHotColdDue, weightedSample, computeAiScores in that file) that computes
hot/cold/due numbers from in-browser session data only (never persisted).
The strategies below are NEW, independent Python re-implementations of the
same *concepts* (hot/cold/due/frequency) against the persistent SQLite
memory container — they do not call or replace that JS. See
MIGRATION_MAP.md for the full mapping.
"""

from __future__ import annotations

import random
from typing import Any, Callable

from .lotto_analyzer import GAME_NUMBER_RANGE
from .config import get_config

LOTTO_PICK_COUNTS: dict[str, int] = {
    "6-42": 6, "6-45": 6, "6-49": 6, "6-55": 6, "6-58": 6,
    "Grand Lotto": 6, "Ultra Lotto": 6, "Super Lotto": 6, "Mega Lotto": 6,
    "2D Lotto": 2, "3D Lotto": 3, "4D Lotto": 4, "6D Lotto": 6,
}


def _cap_confidence(raw: float) -> float:
    cap = get_config()["maximum_displayed_confidence"]
    return round(min(max(raw, 5), cap), 1)


def _sample_size(number_rows: list[dict]) -> int:
    return max((r.get("total_appearances", 0) for r in number_rows), default=0)


# --------------------------------------------------------------------------
# Lotto strategies
# --------------------------------------------------------------------------

def strategy_frequency_balance(pattern: dict, game_name: str) -> dict[str, Any]:
    count = LOTTO_PICK_COUNTS.get(game_name, 6)
    number_rows = pattern["hot_numbers"] + pattern["cold_numbers"]
    # Balance: half from top overall appearance_rate, half from least seen (avoids all-hot bias)
    by_rate = sorted(number_rows, key=lambda r: r.get("appearance_rate", 0), reverse=True)
    pick = sorted({r["number_value"] for r in by_rate[:count]})[:count]
    return {
        "strategy_id": "lotto_frequency_balance_v1",
        "strategy_name": "Frequency Balance Strategy",
        "strategy_version": "1.0",
        "suggested_pick": pick,
        "statistical_basis": "Overall historical appearance rate per number.",
        "confidence_score": _cap_confidence(55 + len(number_rows) * 0.2),
        "data_sample_size": _sample_size(number_rows),
        "risk_level": "Balanced",
        "reasoning_summary": "Numbers with the highest overall historical appearance rate in this game.",
    }


def strategy_recent_trend(pattern: dict, game_name: str) -> dict[str, Any]:
    count = LOTTO_PICK_COUNTS.get(game_name, 6)
    number_rows = pattern["hot_numbers"] + pattern["cold_numbers"] + pattern["overdue_numbers"]
    by_trend = sorted(number_rows, key=lambda r: r.get("trend_score", 0), reverse=True)
    pick = sorted({r["number_value"] for r in by_trend[:count]})[:count]
    return {
        "strategy_id": "lotto_recent_trend_v1",
        "strategy_name": "Recent Trend Strategy",
        "strategy_version": "1.0",
        "suggested_pick": pick,
        "statistical_basis": "Recent-10-draw frequency compared against long-term average.",
        "confidence_score": _cap_confidence(50 + len(number_rows) * 0.15),
        "data_sample_size": _sample_size(number_rows),
        "risk_level": "Experimental",
        "reasoning_summary": "Numbers whose short-term appearance rate is rising fastest versus their long-term average.",
    }


def strategy_hot_cold_balance(pattern: dict, game_name: str) -> dict[str, Any]:
    count = LOTTO_PICK_COUNTS.get(game_name, 6)
    half = max(count // 2, 1)
    hot_pick = [r["number_value"] for r in pattern["hot_numbers"][:half]]
    cold_pick = [r["number_value"] for r in pattern["cold_numbers"][:count - half]]
    pick = sorted(set(hot_pick + cold_pick))[:count]
    while len(pick) < count and GAME_NUMBER_RANGE.get(game_name):
        candidate = random.randint(1, GAME_NUMBER_RANGE[game_name])
        if candidate not in pick:
            pick.append(candidate)
    return {
        "strategy_id": "lotto_hot_cold_balance_v1",
        "strategy_name": "Hot and Cold Balance Strategy",
        "strategy_version": "1.0",
        "suggested_pick": sorted(pick),
        "statistical_basis": "Mix of highest hot-score and highest cold-score numbers.",
        "confidence_score": _cap_confidence(52),
        "data_sample_size": _sample_size(pattern["hot_numbers"] + pattern["cold_numbers"]),
        "risk_level": "Balanced",
        "reasoning_summary": "Deliberately blends frequently-drawn and rarely-drawn numbers to avoid an all-hot or all-cold bias.",
    }


def strategy_overdue(pattern: dict, game_name: str) -> dict[str, Any]:
    count = LOTTO_PICK_COUNTS.get(game_name, 6)
    pick = sorted(r["number_value"] for r in pattern["overdue_numbers"][:count])
    return {
        "strategy_id": "lotto_overdue_v1",
        "strategy_name": "Overdue Number Strategy",
        "strategy_version": "1.0",
        "suggested_pick": pick,
        "statistical_basis": "Draws elapsed since each number's last appearance.",
        "confidence_score": _cap_confidence(45),
        "data_sample_size": _sample_size(pattern["overdue_numbers"]),
        "risk_level": "Experimental",
        "reasoning_summary": "Numbers that have gone the longest without appearing, based on historical gap tracking only.",
    }


def strategy_pair_frequency(pattern: dict, game_name: str) -> dict[str, Any]:
    count = LOTTO_PICK_COUNTS.get(game_name, 6)
    pairs = pattern["pattern_categories"].get("Number Pairs", [])
    nums: list[int] = []
    for p in pairs:
        for part in str(p["combination_value"]).split("-"):
            if part.isdigit():
                v = int(part)
                if v not in nums:
                    nums.append(v)
        if len(nums) >= count:
            break
    pick = sorted(nums[:count])
    return {
        "strategy_id": "lotto_pair_frequency_v1",
        "strategy_name": "Pair Frequency Strategy",
        "strategy_version": "1.0",
        "suggested_pick": pick,
        "statistical_basis": "Most frequently co-occurring number pairs.",
        "confidence_score": _cap_confidence(48),
        "data_sample_size": sum(p.get("occurrence_count", 0) for p in pairs[:10]),
        "risk_level": "Balanced",
        "reasoning_summary": "Built from number pairs that have historically co-occurred most often in this game.",
    }


def strategy_odd_even_balance(pattern: dict, game_name: str) -> dict[str, Any]:
    count = LOTTO_PICK_COUNTS.get(game_name, 6)
    max_number = GAME_NUMBER_RANGE.get(game_name)
    ratios = pattern["pattern_categories"].get("Odd Even Ratio", [])
    target_ratio = ratios[0]["combination_value"] if ratios else f"{count // 2}-{count - count // 2}"
    try:
        odd_n, even_n = (int(x) for x in target_ratio.split("-"))
    except ValueError:
        odd_n, even_n = count // 2, count - count // 2

    pick: list[int] = []
    if max_number:
        odds = [n for n in range(1, max_number + 1) if n % 2 == 1]
        evens = [n for n in range(1, max_number + 1) if n % 2 == 0]
        random.shuffle(odds); random.shuffle(evens)
        pick = sorted(odds[:odd_n] + evens[:even_n])[:count]
    return {
        "strategy_id": "lotto_odd_even_balance_v1",
        "strategy_name": "Odd Even Balance Strategy",
        "strategy_version": "1.0",
        "suggested_pick": pick,
        "statistical_basis": f"Most common historical odd/even ratio: {target_ratio}.",
        "confidence_score": _cap_confidence(40),
        "data_sample_size": ratios[0]["occurrence_count"] if ratios else 0,
        "risk_level": "Conservative",
        "reasoning_summary": f"Matches this game's most frequently observed odd-to-even split ({target_ratio}).",
    }


def strategy_random_diversity(pattern: dict, game_name: str) -> dict[str, Any]:
    """Control/baseline strategy — pure random pick, used to compare other strategies against chance."""
    count = LOTTO_PICK_COUNTS.get(game_name, 6)
    max_number = GAME_NUMBER_RANGE.get(game_name, 42)
    pick = sorted(random.sample(range(1, max_number + 1), min(count, max_number)))
    return {
        "strategy_id": "lotto_random_control_v1",
        "strategy_name": "Random Diversity Strategy (Baseline)",
        "strategy_version": "1.0",
        "suggested_pick": pick,
        "statistical_basis": "Uniform random selection — no pattern basis.",
        "confidence_score": 5.0,
        "data_sample_size": 0,
        "risk_level": "Experimental",
        "reasoning_summary": "A random baseline pick used only to measure whether other strategies outperform chance.",
    }


LOTTO_STRATEGIES: dict[str, Callable[[dict, str], dict[str, Any]]] = {
    "lotto_frequency_balance_v1": strategy_frequency_balance,
    "lotto_recent_trend_v1": strategy_recent_trend,
    "lotto_hot_cold_balance_v1": strategy_hot_cold_balance,
    "lotto_overdue_v1": strategy_overdue,
    "lotto_pair_frequency_v1": strategy_pair_frequency,
    "lotto_odd_even_balance_v1": strategy_odd_even_balance,
    "lotto_random_control_v1": strategy_random_diversity,
}

LOTTO_STRATEGY_RISK_TIERS = {
    "Conservative": ["lotto_odd_even_balance_v1", "lotto_frequency_balance_v1"],
    "Balanced": ["lotto_frequency_balance_v1", "lotto_hot_cold_balance_v1", "lotto_pair_frequency_v1"],
    "Experimental": ["lotto_recent_trend_v1", "lotto_overdue_v1", "lotto_random_control_v1"],
}


# --------------------------------------------------------------------------
# Color Game strategies
# --------------------------------------------------------------------------

def cg_strategy_frequency(pattern: dict, platform: str, game_name: str) -> dict[str, Any]:
    freq = pattern.get("color_frequency", {})
    top = max(freq.items(), key=lambda kv: kv[1])[0] if freq else None
    return {
        "strategy_id": "cg_frequency_v1",
        "strategy_name": "Frequency Strategy",
        "strategy_version": "1.0",
        "suggested_pick": {"color": top},
        "statistical_basis": "Overall historical color frequency for this platform+game.",
        "confidence_score": _cap_confidence(50 + sum(freq.values()) * 0.1),
        "data_sample_size": sum(freq.values()),
        "risk_level": "Balanced",
        "reasoning_summary": f"'{top}' has appeared most often historically on this platform/game." if top else "Not enough data yet.",
    }


def cg_strategy_transition(pattern: dict, platform: str, game_name: str) -> dict[str, Any]:
    seqs = pattern.get("sequence_patterns", {}).get("Color Sequence", [])
    top = seqs[0] if seqs else None
    return {
        "strategy_id": "cg_transition_v1",
        "strategy_name": "Transition Strategy",
        "strategy_version": "1.0",
        "suggested_pick": {"color": top["successor_result"] if top else None},
        "statistical_basis": "What historically followed the most recent 2-result sequence.",
        "confidence_score": _cap_confidence((top["estimated_probability"] * 100) if top else 20),
        "data_sample_size": top["occurrence_count"] if top else 0,
        "risk_level": "Experimental",
        "reasoning_summary": (
            f"After '{top['sequence_value']}', the result was historically '{top['successor_result']}' "
            f"{top['successor_count']} of {top['occurrence_count']} times." if top else "Not enough sequence data yet."
        ),
    }


def cg_strategy_streak_reversal(pattern: dict, platform: str, game_name: str) -> dict[str, Any]:
    streak = pattern.get("current_streak", {})
    max_streak = pattern.get("max_historical_streak", 0)
    value, length = streak.get("value"), streak.get("length", 0)
    reversal_likely = max_streak > 0 and length >= max(max_streak - 1, 2)
    freq = pattern.get("color_frequency", {})
    alt = next((c for c in freq if c != value), None)
    return {
        "strategy_id": "cg_streak_reversal_v1",
        "strategy_name": "Streak Reversal Strategy",
        "strategy_version": "1.0",
        "suggested_pick": {"color": alt if reversal_likely else value},
        "statistical_basis": f"Current streak: {value} x{length}; historical max streak: {max_streak}.",
        "confidence_score": _cap_confidence(35 + (10 if reversal_likely else 0)),
        "data_sample_size": length,
        "risk_level": "Experimental",
        "reasoning_summary": (
            f"Current streak ({length}) is near the historical maximum ({max_streak}), so a reversal is suggested."
            if reversal_likely else
            f"Current streak ({length}) is well below the historical maximum ({max_streak}); continuation suggested."
        ),
    }


def cg_strategy_random_control(pattern: dict, platform: str, game_name: str) -> dict[str, Any]:
    freq = pattern.get("color_frequency", {})
    choice = random.choice(list(freq.keys())) if freq else None
    return {
        "strategy_id": "cg_random_control_v1",
        "strategy_name": "Random Control Strategy (Baseline)",
        "strategy_version": "1.0",
        "suggested_pick": {"color": choice},
        "statistical_basis": "Uniform random selection among observed colors — no pattern basis.",
        "confidence_score": 5.0,
        "data_sample_size": 0,
        "risk_level": "Experimental",
        "reasoning_summary": "A random baseline pick used only to measure whether other strategies outperform chance.",
    }


COLOR_GAME_STRATEGIES: dict[str, Callable[[dict, str, str], dict[str, Any]]] = {
    "cg_frequency_v1": cg_strategy_frequency,
    "cg_transition_v1": cg_strategy_transition,
    "cg_streak_reversal_v1": cg_strategy_streak_reversal,
    "cg_random_control_v1": cg_strategy_random_control,
}

COLOR_GAME_STRATEGY_RISK_TIERS = {
    "Conservative": ["cg_frequency_v1"],
    "Balanced": ["cg_frequency_v1", "cg_transition_v1"],
    "Experimental": ["cg_transition_v1", "cg_streak_reversal_v1", "cg_random_control_v1"],
}
