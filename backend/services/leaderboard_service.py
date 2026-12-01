"""
backend/services/leaderboard_service.py

Real, backend-computed nationwide leaderboard data — replaces the frontend's
previous hardcoded/random fake leaderboard entries. Every field returned
here comes from an actual persisted record (ColorGameResult for Color
Games, PredictionHistory for Lotto); nothing is fabricated. If there is
genuinely no qualifying data yet, the list is empty and the frontend is
expected to show a real empty state — never seed data.

Privacy: usernames are masked SERVER-SIDE before leaving this process (this
endpoint returns other users' data, unlike every other route in this app
which is scoped to gs.current_user_id()) — the raw username of another
player must never cross the network, so masking cannot be a frontend-only
concern here.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

logger = logging.getLogger("supralotto.leaderboard")

_USERNAME_CACHE: dict[str, str] = {}


def _use_database() -> bool:
    return bool(os.environ.get("DATABASE_URL", "").strip()) or os.environ.get("SUPRALOTTO_D1") == "1"


def _mask_username(username: Optional[str]) -> str:
    """Same masking convention already used by the (now-replaced) frontend
    fake-data generator: every character except the last 2 is replaced
    with '*'. Kept here so this data is masked before it ever reaches the
    frontend for this endpoint."""
    if not username:
        return "Player"
    username = str(username)
    if len(username) <= 2:
        return "*" * len(username)
    return ("*" * (len(username) - 2)) + username[-2:]


def _masked_username_for(user_id: Optional[str]) -> str:
    if not user_id:
        return "Player"
    if user_id in _USERNAME_CACHE:
        return _USERNAME_CACHE[user_id]
    try:
        import google_sheets as gs
        profile = gs.get_or_create_user(user_id)
        masked = _mask_username(profile.get("username") if profile else None)
    except Exception as exc:
        logger.warning("[LEADERBOARD] Could not resolve username for masking: %s", type(exc).__name__)
        masked = "Player"
    _USERNAME_CACHE[user_id] = masked
    return masked


def _color_games_module():
    """Same drop-in-replacement alias app.py already uses (db.services vs
    storage.color_games_excel_storage) — resolved lazily here so this
    module has no import-order dependency on app.py."""
    if _use_database():
        from db import services as color_games
        return color_games
    from storage import color_games_excel_storage as color_games
    return color_games


def get_color_game_leaderboard(limit: int = 10, offset: int = 0) -> dict[str, Any]:
    """Paginated WIN rows across ALL users (nationwide), sourced from the
    same color_games module app.py already uses (works identically whether
    the backend is Postgres/SQLAlchemy or Excel — both already persist AI
    Pick/Match Count/Result Status per-row).

    Returns {"records": [...], "total": N, "has_more": bool} — never the
    full history in one response; the frontend paginates via limit/offset
    (10 per page, "Load More"). `total` is the count of ALL qualifying win
    rows (not just this page), so the UI can show "Showing X of Y".
    """
    color_games = _color_games_module()
    try:
        rows = color_games.get_color_game_results(user_id=None, include_deleted=False)
    except Exception as exc:
        logger.error("[LEADERBOARD] Could not read Color Game results: %s", exc)
        return {"records": [], "total": 0, "has_more": False}

    wins = [r for r in rows if str(r.get("Result Status", "")).strip().lower() == "win"]
    # Most recent first — "Date Saved" is a "YYYY-MM-DD HH:MM:SS" string, so
    # a plain string sort is chronologically correct without parsing.
    wins.sort(key=lambda r: str(r.get("Date Saved", "")), reverse=True)
    total = len(wins)
    page = wins[offset:offset + limit]

    entries: list[dict[str, Any]] = []
    for row in page:
        dice = [row.get("Dice 1"), row.get("Dice 2"), row.get("Dice 3")]
        dice = [d for d in dice if d]
        entries.append({
            "winning_combination": dice,           # list of color ids, e.g. ["R","R","G"]
            "bonus_number": None,                    # Color Games has no bonus number concept
            "matched_count": row.get("Match Count"),
            "total_numbers": len(dice) or 3,
            "game_name": f"{row.get('Platform', '')} {row.get('Game Name', '')}".strip(),
            "draw_date": row.get("Result Date", ""),
            "draw_time": row.get("Result Time", ""),
            "winner_username": _masked_username_for(row.get("User ID")),
            "prize_amount": None,                    # not tracked per-round in this app
            "status": "Win",
        })
    return {"records": entries, "total": total, "has_more": (offset + len(entries)) < total}


def get_lotto_leaderboard(limit: int = 10, offset: int = 0) -> dict[str, Any]:
    """Paginated full-match lotto predictions across ALL users, sourced from
    PredictionHistory. ONLY available when DATABASE_URL is set — Lotto's
    Excel storage path (storage/lotto_excel_storage.py) only ever stores
    the official draw result itself, never a per-user pick-vs-draw
    evaluation, so there is no equivalent Excel-mode data source. Returns
    an empty page (not fake data) rather than pretending otherwise when
    unavailable.

    Returns {"records": [...], "total": N, "has_more": bool} — same shape
    as get_color_game_leaderboard, for the same "never return full history
    in one response" reason.
    """
    if not _use_database():
        logger.info("[LEADERBOARD] Lotto leaderboard unavailable: DATABASE_URL not set (no per-user pick history in Excel-only mode).")
        return {"records": [], "total": 0, "has_more": False}

    from db.services import get_prediction_history

    try:
        rows = get_prediction_history(user_id=None)
    except Exception as exc:
        logger.error("[LEADERBOARD] Could not read Prediction History: %s", exc)
        return {"records": [], "total": 0, "has_more": False}

    full_matches = []
    for row in rows:
        predicted_raw = str(row.get("Predicted Values", "") or "")
        if not predicted_raw:
            continue
        predicted = [p.strip() for p in predicted_raw.replace("[", "").replace("]", "").replace('"', "").split(",") if p.strip()]
        total = len(predicted)
        match_count = row.get("Match Count")
        if not total or match_count in (None, ""):
            continue
        try:
            match_count = int(match_count)
        except (TypeError, ValueError):
            continue
        is_full_match = match_count == total or str(row.get("Evaluation Result", "")).strip().lower() == "win"
        if not is_full_match:
            continue
        full_matches.append((row, predicted, total, match_count))

    full_matches.sort(key=lambda t: str(t[0].get("Date Evaluated") or t[0].get("Prediction Date") or ""), reverse=True)
    total_matches = len(full_matches)
    page = full_matches[offset:offset + limit]

    entries: list[dict[str, Any]] = []
    for row, predicted, total, match_count in page:
        entries.append({
            "winning_combination": predicted,        # list of winning numbers, e.g. ["02","14","19","24","33","46"]
            "bonus_number": None,                      # not tracked for any currently supported PH lotto game
            "matched_count": match_count,
            "total_numbers": total,
            "game_name": row.get("Game Name", ""),
            "draw_date": row.get("Date Evaluated") or row.get("Prediction Date", ""),
            "draw_time": row.get("Prediction Time", ""),
            "winner_username": _masked_username_for(row.get("User ID")),
            "prize_amount": None,                      # not tracked per-user in this app
            "status": "Win",
        })
    return {"records": entries, "total": total_matches, "has_more": (offset + len(entries)) < total_matches}
