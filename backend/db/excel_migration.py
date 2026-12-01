"""
backend/db/excel_migration.py

One-time, idempotent Excel -> PostgreSQL/SQLite backfill. Run automatically
on app startup (see app.py's startup block) — safe to call on every boot:
it only ever inserts rows whose Record ID does not already exist in the DB,
so a second/third/Nth run after the first successful migration is a fast
no-op scan, never a duplicate insert.

Only Color Game Results is implemented as the reference migration (matching
the fully-wired ColorGameResult model/service). Extending this to Lotto/
Predictions/etc. is the same three-step shape: read_rows() from the Excel
sheet -> map headers to the target model's columns -> INSERT ... WHERE NOT
EXISTS (via get_by_id check before add()).
"""

from __future__ import annotations

import logging

from storage import excel_manager as em
from storage.color_games_excel_storage import RESULT_HEADERS, RESULT_SHEET_NAMES
from . import models as m
from .repositories import ColorGameResultRepository
from .session import get_session

logger = logging.getLogger("supralotto.excel_migration")


def migrate_color_game_results() -> dict[str, int]:
    """Reads every row from every Color Games Excel sheet and inserts any
    Record ID not already present in the DB. Returns
    {"scanned": N, "inserted": N, "skipped_existing": N}."""
    scanned = inserted = skipped = 0
    with get_session() as session:
        repo = ColorGameResultRepository(session)
        for sheet in RESULT_SHEET_NAMES:
            for row in em.read_rows(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS):
                record_id = str(row.get("Record ID", "")).strip()
                if not record_id:
                    continue
                scanned += 1
                if repo.get_by_id(record_id) is not None:
                    skipped += 1
                    continue
                match_count = row.get("Match Count", "")
                try:
                    match_count_val = int(match_count) if str(match_count).strip() != "" else None
                except (TypeError, ValueError):
                    match_count_val = None
                db_row = m.ColorGameResult(
                    id=record_id,
                    user_id=str(row.get("User ID", "")).strip() or None,
                    platform=str(row.get("Platform", "")),
                    game_name=str(row.get("Game Name", "")),
                    round_id=str(row.get("Round ID", "")).strip() or None,
                    result_category=sheet,
                    result_date=str(row.get("Result Date", "")),
                    result_time=str(row.get("Result Time", "")),
                    winning_color=row.get("Winning Color", ""),
                    winning_number=str(row.get("Winning Number", "")),
                    big_or_small=row.get("Big or Small", ""),
                    odd_or_even=row.get("Odd or Even", ""),
                    dice_1=row.get("Dice 1", ""), dice_2=row.get("Dice 2", ""), dice_3=row.get("Dice 3", ""),
                    result_combination=row.get("Result Combination", ""),
                    source=row.get("Source", ""),
                    status=row.get("Status", "Active") or "Active",
                    notes=row.get("Notes", ""),
                    ai_pick_1=row.get("AI Pick 1", ""), ai_pick_2=row.get("AI Pick 2", ""), ai_pick_3=row.get("AI Pick 3", ""),
                    match_count=match_count_val,
                    result_status=row.get("Result Status", ""),
                    streak_color=row.get("Streak Color", ""),
                    strategy=row.get("Strategy", ""),
                    confidence=str(row.get("Confidence", "")),
                    date_saved=row.get("Date Saved", ""),
                    last_updated=row.get("Last Updated", ""),
                )
                session.add(db_row)
                inserted += 1
        session.commit()
    logger.info("[EXCEL->DB MIGRATION] Color Games: scanned=%s inserted=%s skipped_existing=%s", scanned, inserted, skipped)
    return {"scanned": scanned, "inserted": inserted, "skipped_existing": skipped}


def run_startup_migration() -> None:
    """Called once at app boot (idempotent). Any failure here is logged but
    never crashes app startup — the app must still boot and serve requests
    even if the one-time backfill hits an unexpected row shape."""
    try:
        result = migrate_color_game_results()
        logger.info("[EXCEL->DB MIGRATION] Startup migration complete: %s", result)
    except Exception as exc:
        logger.error("[EXCEL->DB MIGRATION ERROR] Startup migration failed (app will continue booting): %s", exc)
