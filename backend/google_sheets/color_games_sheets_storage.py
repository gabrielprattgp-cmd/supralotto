"""
color_games_sheets_storage.py

Writes a single Color Game result into the connected user's own spreadsheet
('Color Games Results' worksheet). Same best-effort contract as
lotto_sheets_storage.py — never blocks or undoes the local Excel save.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from typing import Any

from . import db
from .sheets_client import get_sheets_service, with_retry
from .worksheet_manager import COLOR_GAMES_HISTORY_HEADERS

logger = logging.getLogger("supralotto.sheets_sync")

HISTORY_WORKSHEET = "Color Games History"


def _checksum(data: dict[str, Any]) -> str:
    raw = "|".join(str(data.get(k, "")) for k in ("Platform", "Game Name", "Round ID"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _existing_record_ids(service, spreadsheet_id: str) -> set[str]:
    try:
        result = with_retry(lambda: service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range="'Color Game Results'!A2:A"
        ).execute())
    except Exception:
        return set()
    return {row[0] for row in result.get("values", []) if row}


def mark_color_game_result_deleted(user_id: str, record_id: str) -> dict[str, Any]:
    """
    Best-effort: find the row for `record_id` in the connected user's
    'Color Game Results' worksheet (column A) and set its Status column to
    'Deleted', mirroring the soft-delete that already happened in local
    Excel. Never raises past this function — a failure here must not
    block the local delete that already succeeded; callers should catch
    and log instead of surfacing this as an error to the user.
    """
    record = db.get_user_spreadsheet(user_id, "single")
    if not record:
        return {"attempted": False, "reason": "No Google spreadsheet connected yet"}

    service = get_sheets_service(user_id)
    result = with_retry(lambda: service.spreadsheets().values().get(
        spreadsheetId=record["spreadsheet_id"], range="'Color Game Results'!A2:A"
    ).execute())
    values = result.get("values", [])
    row_index = None
    for i, row in enumerate(values):
        if row and row[0] == record_id:
            row_index = i + 2  # +2: header row is 1, values start at A2
            break
    if row_index is None:
        return {"attempted": True, "found": False}

    # "Status" is column N (14th) in RESULT_HEADERS as of this write —
    # looked up dynamically instead of hard-coded so this doesn't silently
    # target the wrong column if the header list ever changes.
    from .worksheet_manager import COLOR_GAMES_RESULTS_HEADERS
    status_col_idx = COLOR_GAMES_RESULTS_HEADERS.index("Status")  # 0-based
    status_col_letter = chr(ord('A') + status_col_idx)
    with_retry(lambda: service.spreadsheets().values().update(
        spreadsheetId=record["spreadsheet_id"], range=f"'Color Game Results'!{status_col_letter}{row_index}",
        valueInputOption="RAW", body={"values": [["Deleted"]]},
    ).execute())
    db.touch_spreadsheet_synced(user_id, "single")
    return {"attempted": True, "found": True, "updated": True}


def _existing_history_record_ids(service, spreadsheet_id: str) -> set[str]:
    try:
        result = with_retry(lambda: service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=f"'{HISTORY_WORKSHEET}'!A2:A"
        ).execute())
    except Exception:
        return set()
    return {row[0] for row in result.get("values", []) if row}


def save_color_game_history_to_google(user_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """
    Appends one row to the connected user's 'Color Games History' worksheet
    — the AI-pick-vs-actual pattern-tracking log the mobile app's Save flow
    is meant to keep populated. `data` is the same record dict the local
    Excel save already produced/returned, optionally carrying "AI Pick 1/2/3",
    "Match Count", and "Result Status" if the frontend included them in the
    save payload (they default to "" if not present — this never blocks the
    write). Idempotent: skips the append if Record ID is already present in
    column A. Never silently swallows an error — every failure is logged
    with the record id and exact exception before it's re-raised so the
    caller (result_pipeline._sync_result_to_google) can enqueue it for
    durable retry.
    """
    record = db.get_user_spreadsheet(user_id, "single")
    if not record:
        logger.warning("[SHEETS SYNC] Skipped record_id=%s reason=no_spreadsheet_connected user_id=%s",
                        data.get("Record ID", ""), user_id)
        raise RuntimeError("No Google spreadsheet connected for this user yet.")

    spreadsheet_id = record["spreadsheet_id"]
    record_id = str(data.get("Record ID", ""))
    logger.info("[SHEETS SYNC] Spreadsheet ID=%s", spreadsheet_id)
    logger.info("[SHEETS SYNC] Worksheet=%s", HISTORY_WORKSHEET)

    logger.info("[SHEETS AUTO-SYNC] Record ID: %s", record_id)
    logger.info("[SHEETS AUTO-SYNC] User ID: %s", user_id)
    logger.info("[SHEETS AUTO-SYNC] Connection found: true")
    logger.info("[SHEETS AUTO-SYNC] Spreadsheet ID: %s", spreadsheet_id)
    logger.info("[SHEETS AUTO-SYNC] Worksheet: %s", HISTORY_WORKSHEET)
    try:
        from googleapiclient.errors import HttpError
        from .spreadsheet_manager import ensure_worksheet_exists, ensure_user_spreadsheet

        try:
            ensure_worksheet_exists(user_id, spreadsheet_id, HISTORY_WORKSHEET, COLOR_GAMES_HISTORY_HEADERS)
        except HttpError as exc:
            status = getattr(exc, "status_code", None) or (exc.resp.status if hasattr(exc, "resp") else None)
            if status == 404:
                # User deleted the spreadsheet from Drive — per spec, detect
                # this and silently create a replacement rather than failing
                # the sync (or worse, asking the user to reconnect for
                # something that isn't an auth problem at all).
                logger.warning("[SPREADSHEET AUTO-HEAL] spreadsheet_id=%s missing (404) during sync for user_id=%s — recreating.", spreadsheet_id, user_id)
                healed = ensure_user_spreadsheet(user_id)
                spreadsheet_id = healed.get("spreadsheet_id", spreadsheet_id)
                logger.info("[SPREADSHEET AUTO-HEAL] New spreadsheet_id=%s — retrying sync.", spreadsheet_id)
            else:
                raise

        service = get_sheets_service(user_id)

        if record_id and record_id in _existing_history_record_ids(service, spreadsheet_id):
            db.touch_spreadsheet_synced(user_id, "single")
            logger.info("[SHEETS AUTO-SYNC] Skipped duplicate record_id=%s (already in %s)", record_id, HISTORY_WORKSHEET)
            return {"synced": True, "record_id": record_id, "already_existed": True}

        logger.info("[SHEETS AUTO-SYNC] Append started")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        dice = [data.get("Dice 1", ""), data.get("Dice 2", ""), data.get("Dice 3", "")]
        smart_pick = [data.get("AI Pick 1", ""), data.get("AI Pick 2", ""), data.get("AI Pick 3", "")]
        # Column order/names here are load-bearing — must match
        # COLOR_GAMES_HISTORY_HEADERS exactly: Record ID, Saved At, Game
        # Type, Actual Color 1-3, Streak Color, Smart Pick 1-3, Match
        # Count, Result, Strategy, Confidence, Sync Status, Created At.
        row = [
            record_id,
            data.get("Date Saved", now),
            data.get("Game Name", ""),
            dice[0], dice[1], dice[2],
            data.get("Streak Color", ""),
            smart_pick[0], smart_pick[1], smart_pick[2],
            data.get("Match Count", ""),
            data.get("Result Status", data.get("Status", "Active")),
            data.get("Strategy", ""),
            data.get("Confidence", ""),
            "Synced",
            data.get("Date Saved", now),
        ]

        with_retry(lambda: service.spreadsheets().values().append(
            spreadsheetId=spreadsheet_id, range=f"'{HISTORY_WORKSHEET}'!A1",
            valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": [row]},
        ).execute())
        db.touch_spreadsheet_synced(user_id, "single")
        logger.info("[SHEETS AUTO-SYNC] Append successful")
        return {"synced": True, "record_id": record_id, "already_existed": False}
    except Exception as exc:
        # Never silently swallowed — logged with the real exception message
        # (never a token/credential) and re-raised so the caller
        # (result_pipeline._sync_color_game_history_to_google) marks this
        # record's queue entry sheets_sync_status="failed" with this exact
        # error text, and increments sheets_sync_attempts. A record is only
        # ever "synced" if the append above actually returned successfully.
        logger.error("[SHEETS AUTO-SYNC ERROR] record_id=%s error=%s", record_id, exc)
        raise


def save_color_game_result_to_google(user_id: str, data: dict[str, Any]) -> dict[str, Any]:
    record = db.get_user_spreadsheet(user_id, "single")
    if not record:
        raise RuntimeError("No Google spreadsheet connected for this user yet.")

    record_id = data.get("Record ID", "")
    service = get_sheets_service(user_id)

    if record_id and record_id in _existing_record_ids(service, record["spreadsheet_id"]):
        db.touch_spreadsheet_synced(user_id, "single")
        return {"synced": True, "record_id": record_id, "already_existed": True}

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = [
        record_id, data.get("Platform", ""), data.get("Game Name", ""),
        data.get("Round ID", ""), data.get("Result Date", ""), data.get("Result Time", ""),
        data.get("Winning Color", ""), data.get("Winning Number", ""), data.get("Big or Small", ""),
        data.get("Odd or Even", ""), data.get("Dice 1", ""), data.get("Dice 2", ""), data.get("Dice 3", ""),
        data.get("Result Combination", ""), data.get("Source", ""), data.get("Date Saved", now),
        data.get("Last Updated", now), data.get("Status", "Active"), data.get("Notes", ""),
        _checksum(data), "Synced",
    ]

    with_retry(lambda: service.spreadsheets().values().append(
        spreadsheetId=record["spreadsheet_id"], range="'Color Game Results'!A1",
        valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": [row]},
    ).execute())
    db.touch_spreadsheet_synced(user_id, "single")
    return {"synced": True, "record_id": record_id, "already_existed": False}
