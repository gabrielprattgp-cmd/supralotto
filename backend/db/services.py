"""
backend/db/services.py

Business-logic layer for the Postgres/SQLite-backed storage — a DROP-IN
replacement for backend/storage/color_games_excel_storage.py's public
functions (same names, same signatures, same return shapes: plain dicts
keyed by the exact field names the frontend/app.py already use — "Record
ID", "Dice 1", "Result Status", etc.) so app.py can select this module
instead of the Excel one behind a single feature flag with zero route
rewrites required.

Duplicate prevention, win/loss evaluation, and stats computation are
reimplemented here (not imported from the Excel module) so this module has
no dependency on openpyxl/Excel at all — Postgres is the source of truth,
Excel is export-only (see excel_export.py, called from app.py after a
successful write, best-effort, never blocking the response).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from . import models as m
from .repositories import (
    ColorGameResultRepository, LottoResultRepository, PredictionHistoryRepository,
    IntelligentPickHistoryRepository, PatternStatisticsRepository,
)
from .session import get_session

logger = logging.getLogger("supralotto.db_storage")


class DuplicateResultError(Exception):
    pass


class RecordNotFoundError(Exception):
    pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _normalize_color(v: Any) -> str:
    return str(v or "").strip().lower()


def evaluate_prediction(ai_picks: list[Any], actual_dice: list[Any]) -> tuple[Optional[int], Optional[str]]:
    """Identical rule to color_games_excel_storage.evaluate_prediction() —
    kept in lockstep so switching backends never changes a win/loss verdict
    for the same input. See that module's docstring for the full rationale."""
    picks_norm = [_normalize_color(p) for p in ai_picks if _normalize_color(p)]
    if not picks_norm:
        return None, None
    actual_pool = [_normalize_color(d) for d in actual_dice if _normalize_color(d)]
    match_count = 0
    for p in picks_norm:
        if p in actual_pool:
            match_count += 1
            actual_pool.remove(p)
    return match_count, ("win" if match_count > 0 else "loss")


def _row_to_dict(row: m.ColorGameResult) -> dict[str, Any]:
    """Maps the ORM model back to the EXACT dict shape the frontend/app.py
    already expect (the same keys Excel's RESULT_HEADERS used)."""
    return {
        "Record ID": row.id,
        "User ID": row.user_id or "",
        "Platform": row.platform,
        "Game Name": row.game_name,
        "Round ID": row.round_id or "",
        "Result Date": row.result_date or "",
        "Result Time": row.result_time or "",
        "Winning Color": row.winning_color or "",
        "Winning Number": row.winning_number or "",
        "Big or Small": row.big_or_small or "",
        "Odd or Even": row.odd_or_even or "",
        "Dice 1": row.dice_1 or "",
        "Dice 2": row.dice_2 or "",
        "Dice 3": row.dice_3 or "",
        "Result Combination": row.result_combination or "",
        "Source": row.source or "",
        "Date Saved": row.date_saved or "",
        "Last Updated": row.last_updated or "",
        "Status": row.status,
        "Notes": row.notes or "",
        "AI Pick 1": row.ai_pick_1 or "",
        "AI Pick 2": row.ai_pick_2 or "",
        "AI Pick 3": row.ai_pick_3 or "",
        "Match Count": row.match_count if row.match_count is not None else "",
        "Result Status": row.result_status or "",
        "Streak Color": row.streak_color or "",
        "Strategy": row.strategy or "",
        "Confidence": row.confidence or "",
    }


def save_color_game_result(data: dict[str, Any], result_sheet: Optional[str] = None,
                            user_id: Optional[str] = None) -> dict[str, Any]:
    """DB-backed equivalent of color_games_excel_storage.save_color_game_result —
    same duplicate-prevention rule, same server-side win/loss evaluation,
    same return shape (including the transient "_evaluation" key consumed
    by result_pipeline.py and stripped before the HTTP response)."""
    import time as _time
    _t0 = _time.perf_counter()

    platform = str(data.get("Platform", "")).strip()
    game_name = str(data.get("Game Name", "")).strip()
    if not platform or not game_name:
        raise ValueError("Missing required field(s): Platform, Game Name")

    round_id = str(data.get("Round ID", "")).strip()
    dice = (
        str(data.get("Dice 1", "")).strip(),
        str(data.get("Dice 2", "")).strip(),
        str(data.get("Dice 3", "")).strip(),
    )
    result_date = str(data.get("Result Date", ""))
    result_time = str(data.get("Result Time", ""))
    _t_validated = _time.perf_counter()

    with get_session() as session:
        repo = ColorGameResultRepository(session)

        if round_id:
            is_dup = repo.exists_by_round(platform, game_name, round_id)
            dup_message = "Duplicate result: this Platform + Game Name + Round ID already exists."
        else:
            is_dup = repo.exists_by_composite(platform, game_name, result_date, result_time, dice)
            dup_message = "Duplicate result: this exact Platform + Game Name + Result Date/Time + dice combination was already saved."
        _t_dup_checked = _time.perf_counter()
        logger.info("[COLOR SAVE][DB] Duplicate detection result: %s", "DUPLICATE" if is_dup else "unique, proceeding")
        if is_dup:
            raise DuplicateResultError(dup_message)

        now = _now()
        ai_picks = [data.get("AI Pick 1", ""), data.get("AI Pick 2", ""), data.get("AI Pick 3", "")]
        match_count, outcome = evaluate_prediction(ai_picks, list(dice))
        result_status = "" if match_count is None else ("Win" if outcome == "win" else "No Match")

        row = m.ColorGameResult(
            user_id=user_id or None,
            platform=platform,
            game_name=game_name,
            round_id=round_id or None,
            result_category=result_sheet or "Color Game Results",
            result_date=result_date,
            result_time=result_time,
            winning_color=data.get("Winning Color", ""),
            winning_number=str(data.get("Winning Number", "")),
            big_or_small=data.get("Big or Small", ""),
            odd_or_even=data.get("Odd or Even", ""),
            dice_1=dice[0], dice_2=dice[1], dice_3=dice[2],
            result_combination=data.get("Result Combination", ", ".join(d for d in dice if d)),
            source=data.get("Source", "Manual Entry"),
            status=data.get("Status", "Active"),
            notes=data.get("Notes", ""),
            ai_pick_1=ai_picks[0] or "", ai_pick_2=ai_picks[1] or "", ai_pick_3=ai_picks[2] or "",
            match_count=match_count,
            result_status=result_status,
            streak_color=data.get("Streak Color", ""),
            strategy=data.get("Strategy", ""),
            confidence=str(data.get("Confidence", "")),
            date_saved=now,
            last_updated=now,
        )
        repo.add(row)  # add + flush — the actual INSERT round-trip
        _t_inserted = _time.perf_counter()
        session.commit()
        _t_committed = _time.perf_counter()

        logger.info("[COLOR SAVE][DB] Record ID: %s", row.id)
        logger.info("[COLOR SAVE][DB] User ID: %s", user_id)
        logger.info("[COLOR SAVE][DB] Committed to Postgres/SQLite")
        logger.info(
            "[COLOR SAVE TIMING] validate_ms=%.1f duplicate_check_ms=%.1f postgres_insert_ms=%.1f commit_ms=%.1f",
            (_t_validated - _t0) * 1000, (_t_dup_checked - _t_validated) * 1000,
            (_t_inserted - _t_dup_checked) * 1000, (_t_committed - _t_inserted) * 1000,
        )

        # Verification read-back — same defense-in-depth as the Excel path:
        # never report success without confirming the row is actually
        # queryable post-commit.
        verify = repo.get_by_id(row.id)
        logger.info("[COLOR SAVE VERIFY][DB] Found after commit: %s", bool(verify))
        if not verify:
            raise RuntimeError("The result could not be confirmed as saved (DB verification failed).")

        record = _row_to_dict(row)
        record["_evaluation"] = None if match_count is None else {
            "record_id": row.id,
            "predicted_colors": [p for p in ai_picks if p],
            "actual_colors": [d for d in dice if d],
            "match_count": match_count,
            "outcome": outcome,
        }
        return record


def get_color_game_results(platform: Optional[str] = None, game_name: Optional[str] = None,
                            start_date: Optional[str] = None, end_date: Optional[str] = None,
                            result_sheet: Optional[str] = None, include_deleted: bool = False,
                            user_id: Optional[str] = None, limit: Optional[int] = None) -> list[dict[str, Any]]:
    with get_session() as session:
        repo = ColorGameResultRepository(session)
        rows = repo.list(
            user_id=user_id, platform=platform, game_name=game_name,
            result_category=result_sheet, start_date=start_date, end_date=end_date,
            include_deleted=include_deleted, limit=limit,
        )
        logger.info("[COLOR READ][DB] User ID: %s", user_id)
        logger.info("[COLOR READ][DB] Records returned: %s", len(rows))
        return [_row_to_dict(r) for r in rows]


def compute_color_game_stats(platform: Optional[str] = None, game_name: Optional[str] = None,
                              result_sheet: Optional[str] = None, user_id: Optional[str] = None) -> dict[str, Any]:
    # BUG FIX: this previously never received platform/game_name, so Rounds/
    # Wins/Losses/Win Rate silently aggregated EVERY saved game together
    # (Color Games + Pula Puti + any future game mode) instead of scoping
    # to whichever one is actually active. That's what made a brand-new
    # Pula Puti session show a huge pre-existing round count instead of
    # starting fresh.
    rows = get_color_game_results(platform=platform, game_name=game_name, result_sheet=result_sheet, user_id=user_id)
    wins = sum(1 for r in rows if r.get("Result Status") == "Win")
    losses = sum(1 for r in rows if r.get("Result Status") == "No Match")
    rounds = wins + losses
    win_rate = round((wins / rounds) * 100, 2) if rounds else 0.0
    return {"rounds": rounds, "wins": wins, "losses": losses, "win_rate": win_rate, "integrity_ok": True}


def correct_color_game_dice(record_id, dice, *, user_id):
    from storage.color_games_excel_storage import corrected_dice_fields

    with get_session() as session:
        row = session.get(m.ColorGameResult, record_id, with_for_update=True)
        if not row or row.status == "Deleted" or row.user_id not in (None, "", user_id):
            return False
        fields = corrected_dice_fields(row.game_name, dice, [row.ai_pick_1, row.ai_pick_2, row.ai_pick_3])
        row.dice_1, row.dice_2, row.dice_3 = dice
        row.result_combination = fields["Result Combination"]
        row.match_count = fields["Match Count"]
        row.result_status = fields["Result Status"]
        row.last_updated = _now()
        session.commit()
        return True


def update_color_game_result(record_id: str, updates: dict[str, Any], result_sheet: Optional[str] = None) -> bool:
    field_map = {
        "Winning Color": "winning_color", "Winning Number": "winning_number",
        "Big or Small": "big_or_small", "Odd or Even": "odd_or_even",
        "Status": "status", "Notes": "notes", "Match Count": "match_count",
        "Result Status": "result_status",
    }
    mapped = {field_map[k]: v for k, v in updates.items() if k in field_map}
    mapped["last_updated"] = _now()
    with get_session() as session:
        repo = ColorGameResultRepository(session)
        ok = repo.update(record_id, mapped)
        session.commit()
        return ok


def delete_color_game_result(record_id: str, result_sheet: Optional[str] = None, soft_delete: bool = True) -> bool:
    with get_session() as session:
        repo = ColorGameResultRepository(session)
        ok = repo.soft_delete(record_id, _now())
        session.commit()
        return ok


def delete_all_color_game_results(user_id: Optional[str] = None, result_sheet: Optional[str] = None) -> int:
    with get_session() as session:
        repo = ColorGameResultRepository(session)
        cleared = repo.clear_all(user_id, _now())
        session.commit()
        logger.info("[COLOR CLEAR][DB] user_id=%s cleared=%s", user_id, cleared)
        return cleared


# --------------------------------------------------------------------------
# LottoResult — built for Phase 1 of the Google Sheets -> PostgreSQL
# migration audit (backend/db/migration_audit.py). Same shape as
# save_color_game_result/get_color_game_results above: validate -> dedupe
# check -> build ORM row -> add+flush -> commit -> verify -> return dict.
# --------------------------------------------------------------------------

def _lotto_row_to_dict(row: m.LottoResult) -> dict[str, Any]:
    return {
        "Record ID": row.id, "User ID": row.user_id or "", "Game Name": row.game_name,
        "Draw Date": row.draw_date or "", "Draw Time": row.draw_time or "",
        "Winning Combination": row.winning_combination or "", "Jackpot Prize": row.jackpot_prize or "",
        "Number of Winners": row.number_of_winners or "", "Source": row.source or "",
        "Date Saved": row.date_saved or "", "Last Updated": row.last_updated or "",
        "Status": row.status, "Notes": row.notes or "", "Checksum": row.checksum or "",
    }


def save_lotto_result(data: dict[str, Any], user_id: Optional[str] = None) -> dict[str, Any]:
    game_name = str(data.get("Game Name", "")).strip()
    if not game_name:
        raise ValueError("Missing required field: Game Name")
    draw_date = str(data.get("Draw Date", ""))
    draw_time = str(data.get("Draw Time", ""))

    with get_session() as session:
        repo = LottoResultRepository(session)
        if repo.exists_by_draw(game_name, draw_date, draw_time):
            raise DuplicateResultError("Duplicate result: this Game Name + Draw Date + Draw Time already exists.")
        now = _now()
        row = m.LottoResult(
            user_id=user_id or None, game_name=game_name, draw_date=draw_date, draw_time=draw_time,
            winning_combination=data.get("Winning Combination", ""), jackpot_prize=data.get("Jackpot Prize", ""),
            number_of_winners=data.get("Number of Winners", ""), source=data.get("Source", "Manual Entry"),
            status=data.get("Status", "Active"), notes=data.get("Notes", ""), checksum=data.get("Checksum", ""),
            date_saved=now, last_updated=now,
        )
        repo.add(row)
        session.commit()
        logger.info("[LOTTO SAVE][DB] Record ID: %s User ID: %s", row.id, user_id)
        verify = repo.get_by_id(row.id)
        if not verify:
            raise RuntimeError("The result could not be confirmed as saved (DB verification failed).")
        return _lotto_row_to_dict(row)


def get_lotto_results(game_name: Optional[str] = None, start_date: Optional[str] = None,
                       end_date: Optional[str] = None, include_deleted: bool = False,
                       user_id: Optional[str] = None) -> list[dict[str, Any]]:
    with get_session() as session:
        repo = LottoResultRepository(session)
        rows = repo.list(user_id=user_id, game_name=game_name, start_date=start_date,
                          end_date=end_date, include_deleted=include_deleted)
        logger.info("[LOTTO READ][DB] User ID: %s Records returned: %s", user_id, len(rows))
        return [_lotto_row_to_dict(r) for r in rows]


# --------------------------------------------------------------------------
# PredictionHistory — built for Phase 1. No DB-level unique constraint (see
# MIGRATION_AUDIT_SURVEY.md section 1) — dedupe here is application-layer
# only via PredictionHistoryRepository.exists_by_key(), same deterministic
# key shape used by migration_audit.py's _prediction_key().
# --------------------------------------------------------------------------

def _prediction_row_to_dict(row: m.PredictionHistory) -> dict[str, Any]:
    return {
        "Prediction ID": row.id, "User ID": row.user_id or "", "Prediction Type": row.prediction_type or "",
        "Platform": row.platform or "", "Game Name": row.game_name or "",
        "Target Draw or Round": row.target_draw_or_round or "", "Prediction Date": row.prediction_date or "",
        "Prediction Time": row.prediction_time or "", "Predicted Values": row.predicted_values or "",
        "Actual Values": row.actual_values or "", "Strategy ID": row.strategy_id or "",
        "Strategy Version": row.strategy_version or "", "Original Confidence Score": row.original_confidence_score or "",
        "Match Count": row.match_count if row.match_count is not None else "",
        "Evaluation Result": row.evaluation_result or "", "Model Version": row.model_version or "",
        "Date Evaluated": row.date_evaluated or "", "Notes": row.notes or "",
    }


def save_prediction_history(data: dict[str, Any], user_id: Optional[str] = None) -> dict[str, Any]:
    with get_session() as session:
        repo = PredictionHistoryRepository(session)
        prediction_type = data.get("Prediction Type") or None
        platform = data.get("Platform") or None
        game_name = data.get("Game Name") or None
        target = data.get("Target Draw or Round") or None
        pred_date = data.get("Prediction Date") or None
        if repo.exists_by_key(user_id, prediction_type, platform, game_name, target, pred_date):
            raise DuplicateResultError("Duplicate prediction: this Type + Platform + Game Name + Target + Date already exists.")
        row = m.PredictionHistory(
            user_id=user_id or None, prediction_type=prediction_type, platform=platform, game_name=game_name,
            target_draw_or_round=target, prediction_date=pred_date, prediction_time=data.get("Prediction Time"),
            predicted_values=data.get("Predicted Values"), actual_values=data.get("Actual Values"),
            strategy_id=data.get("Strategy ID"), strategy_version=data.get("Strategy Version"),
            original_confidence_score=data.get("Original Confidence Score"),
            match_count=data.get("Match Count") if isinstance(data.get("Match Count"), int) else None,
            evaluation_result=data.get("Evaluation Result"), model_version=data.get("Model Version"),
            date_evaluated=data.get("Date Evaluated"), notes=data.get("Notes"),
        )
        repo.add(row)
        session.commit()
        logger.info("[PREDICTION SAVE][DB] Prediction ID: %s User ID: %s", row.id, user_id)
        verify = repo.get_by_id(row.id)
        if not verify:
            raise RuntimeError("The prediction could not be confirmed as saved (DB verification failed).")
        return _prediction_row_to_dict(row)


def get_prediction_history(user_id: Optional[str] = None) -> list[dict[str, Any]]:
    with get_session() as session:
        repo = PredictionHistoryRepository(session)
        rows = repo.list(user_id=user_id)
        logger.info("[PREDICTION READ][DB] User ID: %s Records returned: %s", user_id, len(rows))
        return [_prediction_row_to_dict(r) for r in rows]


# --------------------------------------------------------------------------
# IntelligentPickHistory — built for Phase 1. Same no-DB-constraint caveat
# as PredictionHistory.
# --------------------------------------------------------------------------

def _pick_row_to_dict(row: m.IntelligentPickHistory) -> dict[str, Any]:
    return {
        "Prediction ID": row.id, "User ID": row.user_id or "", "Platform": row.platform or "",
        "Game Name": row.game_name or "", "Predicted Values": row.picks or "",
        "Source": row.source or "", "Strategy ID": row.strategy or "",
        "Original Confidence Score": row.confidence or "", "Prediction Date": row.generated_at or "",
        "Target Draw or Round": row.evaluated_against_record_id or "",
    }


def save_intelligent_pick(data: dict[str, Any], user_id: Optional[str] = None) -> dict[str, Any]:
    with get_session() as session:
        repo = IntelligentPickHistoryRepository(session)
        generated_at = data.get("Prediction Date") or None
        game_name = data.get("Game Name") or None
        picks = data.get("Predicted Values") or None
        if repo.exists_by_key(user_id, generated_at, game_name, picks):
            raise DuplicateResultError("Duplicate intelligent pick: this Date + Game Name + Picks already exists.")
        row = m.IntelligentPickHistory(
            user_id=user_id or None, platform=data.get("Platform"), game_name=game_name, picks=picks,
            source=data.get("Source", "ai"), strategy=data.get("Strategy ID"),
            confidence=data.get("Original Confidence Score"), generated_at=generated_at,
            evaluated_against_record_id=data.get("Target Draw or Round"),
        )
        repo.add(row)
        session.commit()
        logger.info("[INTELLIGENT PICK SAVE][DB] ID: %s User ID: %s", row.id, user_id)
        verify = repo.get_by_id(row.id)
        if not verify:
            raise RuntimeError("The intelligent pick could not be confirmed as saved (DB verification failed).")
        return _pick_row_to_dict(row)


def get_intelligent_picks(user_id: Optional[str] = None) -> list[dict[str, Any]]:
    with get_session() as session:
        repo = IntelligentPickHistoryRepository(session)
        rows = repo.list(user_id=user_id)
        logger.info("[INTELLIGENT PICK READ][DB] User ID: %s Records returned: %s", user_id, len(rows))
        return [_pick_row_to_dict(r) for r in rows]


# --------------------------------------------------------------------------
# PatternStatistics — built for Phase 1. This IS DB-constrained
# (uq_pattern_stat), so exists_by_key() here is a real safety net, not just
# an application-layer convention.
# --------------------------------------------------------------------------

def _pattern_row_to_dict(row: m.PatternStatistics) -> dict[str, Any]:
    return {
        "Pattern ID": row.id, "User ID": row.user_id or "", "Game Category": row.game_category or "",
        "Platform": row.platform or "", "Game Name": row.game_name or "", "Pattern Type": row.pattern_type or "",
        "Pattern Value": row.pattern_value or "", "Sample Size": row.sample_size if row.sample_size is not None else "",
        "Occurrence Count": row.occurrence_count if row.occurrence_count is not None else "",
        "Rolling Window": row.rolling_window if row.rolling_window is not None else "",
        "Calculated Score": float(row.calculated_score) if row.calculated_score is not None else "",
        "First Observed": row.first_observed or "", "Last Observed": row.last_observed or "",
        "Last Updated": row.last_updated or "", "Model Version": row.model_version or "",
    }


def save_pattern_statistic(data: dict[str, Any], user_id: Optional[str] = None) -> dict[str, Any]:
    with get_session() as session:
        repo = PatternStatisticsRepository(session)
        game_category = data.get("Game Category") or None
        platform = data.get("Platform") or None
        game_name = data.get("Game Name") or None
        pattern_type = data.get("Pattern Type") or None
        pattern_value = data.get("Pattern Value") or None
        if repo.exists_by_key(user_id, game_category, platform, game_name, pattern_type, pattern_value):
            raise DuplicateResultError("Duplicate pattern statistic: this Category + Platform + Game + Type + Value already exists.")
        row = m.PatternStatistics(
            user_id=user_id or None, game_category=game_category, platform=platform, game_name=game_name,
            pattern_type=pattern_type, pattern_value=pattern_value,
            sample_size=data.get("Sample Size") if isinstance(data.get("Sample Size"), int) else None,
            occurrence_count=data.get("Occurrence Count") if isinstance(data.get("Occurrence Count"), int) else None,
            rolling_window=data.get("Rolling Window") if isinstance(data.get("Rolling Window"), int) else None,
            calculated_score=data.get("Calculated Score"), first_observed=data.get("First Observed"),
            last_observed=data.get("Last Observed"), last_updated=data.get("Last Updated"),
            model_version=data.get("Model Version"),
        )
        repo.add(row)
        session.commit()
        logger.info("[PATTERN SAVE][DB] ID: %s User ID: %s", row.id, user_id)
        verify = repo.get_by_id(row.id)
        if not verify:
            raise RuntimeError("The pattern statistic could not be confirmed as saved (DB verification failed).")
        return _pattern_row_to_dict(row)


def get_pattern_statistics(user_id: Optional[str] = None) -> list[dict[str, Any]]:
    with get_session() as session:
        repo = PatternStatisticsRepository(session)
        rows = repo.list(user_id=user_id)
        logger.info("[PATTERN READ][DB] User ID: %s Records returned: %s", user_id, len(rows))
        return [_pattern_row_to_dict(r) for r in rows]


# NOTE: Memory Container still has no service-layer function — out of scope
# for Phase 1 of the Google Sheets migration audit (it has no corresponding
# worksheet). Left as a follow-up per MIGRATION_NOTES.md.
