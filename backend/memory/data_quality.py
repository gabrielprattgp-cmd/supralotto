"""
data_quality.py

Assigns a 0-100 Data Quality Score to each record synced into memory.
Records below config['minimum_data_quality_score'] are excluded from
Intelligent Pick generation (but are still stored, never deleted).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def score_lotto_record(row: dict[str, Any]) -> tuple[int, list[str]]:
    """Returns (score, issues). Starts at 100, deducts per problem found."""
    score = 100
    issues: list[str] = []

    game = str(row.get("Game Name", "")).strip()
    date = str(row.get("Draw Date", "")).strip()
    combo = str(row.get("Winning Combination", "")).strip()

    if not date:
        score -= 30; issues.append("Missing date")
    elif not _DATE_RE.match(date):
        score -= 10; issues.append("Non-standard date format")
    else:
        try:
            if datetime.strptime(date, "%Y-%m-%d") > datetime.now():
                score -= 25; issues.append("Future date")
        except ValueError:
            score -= 15; issues.append("Unparseable date")

    if not game:
        score -= 30; issues.append("Missing game name")

    if not combo:
        score -= 30; issues.append("Missing winning combination")
    else:
        nums = re.findall(r"\d+", combo)
        expected_len = {
            "2D Lotto": 2, "3D Lotto": 3, "4D Lotto": 4, "6D Lotto": 6,
        }.get(game)
        if expected_len and len(nums) != expected_len:
            score -= 15; issues.append("Invalid Lotto combination length")
        if expected_len is None and len(nums) >= 2 and len(set(nums)) != len(nums):
            score -= 15; issues.append("Duplicate Lotto number in combination")

    return max(score, 0), issues


def score_color_game_record(row: dict[str, Any]) -> tuple[int, list[str]]:
    score = 100
    issues: list[str] = []

    platform = str(row.get("Platform", "")).strip()
    game = str(row.get("Game Name", "")).strip()
    round_id = str(row.get("Round ID", "")).strip()
    color = str(row.get("Winning Color", "")).strip()
    big_small = str(row.get("Big or Small", "")).strip()
    odd_even = str(row.get("Odd or Even", "")).strip()
    date = str(row.get("Result Date", "")).strip()

    if not platform:
        score -= 20; issues.append("Missing platform")
    if not game:
        score -= 20; issues.append("Missing game name")
    if not round_id:
        score -= 30; issues.append("Missing Color Game round ID")

    if date:
        if not _DATE_RE.match(date):
            score -= 10; issues.append("Non-standard date format")
        else:
            try:
                if datetime.strptime(date, "%Y-%m-%d") > datetime.now():
                    score -= 25; issues.append("Future date")
            except ValueError:
                score -= 10; issues.append("Unparseable date")

    if big_small and big_small.lower() not in ("big", "small"):
        score -= 10; issues.append("Invalid Big or Small classification")
    if odd_even and odd_even.lower() not in ("odd", "even"):
        score -= 10; issues.append("Invalid Odd or Even classification")
    if not color and not row.get("Winning Number"):
        score -= 15; issues.append("Missing result value (no color or number)")

    return max(score, 0), issues
