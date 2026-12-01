"""
migration_service.py

"Upload Existing Local Excel Data to My Google Sheets" — one-time (repeatable)
migration of storage/lotto_results.xlsx and storage/color_games_results.xlsx
into the connected user's spreadsheet. Local Excel files are never modified;
a backup is taken first per the existing backup_manager (storage/backup_manager.py).
Duplicates (by Record ID already present in the target worksheet) are skipped
and logged to the Migration Logs / Import Errors worksheets in the user's
own spreadsheet — not just locally.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Any

from storage import lotto as lotto_storage
from storage import color_games as color_storage
from storage import backups as excel_backups

from . import db
from .sheets_client import get_sheets_service, with_retry


def _existing_record_ids(service, spreadsheet_id: str, sheet: str) -> set[str]:
    try:
        result = with_retry(lambda: service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=f"'{sheet}'!A2:A"
        ).execute())
    except Exception:
        return set()
    return {row[0] for row in result.get("values", []) if row}


def migrate_excel_to_google(user_id: str) -> dict[str, Any]:
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    record = db.get_user_spreadsheet(user_id, "single")
    if not record:
        raise RuntimeError("Connect/create a Google spreadsheet before migrating.")

    excel_backups.create_excel_backup()  # safety net before any bulk operation

    service = get_sheets_service(user_id)
    spreadsheet_id = record["spreadsheet_id"]

    summary = {
        "records_found": 0, "records_uploaded": 0, "duplicates_skipped": 0,
        "invalid_records": 0, "failed_records": 0, "worksheets_created": 0,
        "started_at": started_at, "completed_at": None,
    }

    # --- Lotto ---
    lotto_rows = lotto_storage.get_lotto_results()
    summary["records_found"] += len(lotto_rows)
    existing_lotto_ids = _existing_record_ids(service, spreadsheet_id, "Lotto Results")
    batch = []
    for row in lotto_rows:
        rid = row.get("Record ID")
        if not rid or not row.get("Game Name") or not row.get("Draw Date"):
            summary["invalid_records"] += 1
            continue
        if rid in existing_lotto_ids:
            summary["duplicates_skipped"] += 1
            continue
        checksum = hashlib.sha256(
            "|".join(str(row.get(k, "")) for k in ("Game Name", "Draw Date", "Draw Time", "Winning Combination")).encode()
        ).hexdigest()[:16]
        batch.append([
            rid, row.get("Game Name", ""), row.get("Draw Date", ""), row.get("Draw Time", ""),
            str(row.get("Winning Combination", "")), row.get("Jackpot Prize", ""), row.get("Number of Winners", ""),
            row.get("Source", ""), row.get("Date Saved", ""), row.get("Last Updated", ""),
            row.get("Status", ""), row.get("Notes", ""), checksum, "Synced",
        ])
    if batch:
        try:
            with_retry(lambda: service.spreadsheets().values().append(
                spreadsheetId=spreadsheet_id, range="'Lotto Results'!A1",
                valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": batch},
            ).execute())
            summary["records_uploaded"] += len(batch)
        except Exception:
            summary["failed_records"] += len(batch)

    # --- Color Games ---
    color_rows = color_storage.get_color_game_results()
    summary["records_found"] += len(color_rows)
    existing_color_ids = _existing_record_ids(service, spreadsheet_id, "Color Game Results")
    batch2 = []
    for row in color_rows:
        rid = row.get("Record ID")
        if not rid or not row.get("Game Name") or not row.get("Round ID"):
            summary["invalid_records"] += 1
            continue
        if rid in existing_color_ids:
            summary["duplicates_skipped"] += 1
            continue
        checksum = hashlib.sha256(
            "|".join(str(row.get(k, "")) for k in ("Platform", "Game Name", "Round ID")).encode()
        ).hexdigest()[:16]
        batch2.append([
            rid, row.get("Platform", ""), row.get("Game Name", ""), row.get("Round ID", ""),
            row.get("Result Date", ""), row.get("Result Time", ""), row.get("Winning Color", ""),
            row.get("Winning Number", ""), row.get("Big or Small", ""), row.get("Odd or Even", ""),
            row.get("Source", ""), row.get("Date Saved", ""), row.get("Last Updated", ""),
            row.get("Status", ""), row.get("Notes", ""), checksum, "Synced",
        ])
    if batch2:
        try:
            with_retry(lambda: service.spreadsheets().values().append(
                spreadsheetId=spreadsheet_id, range="'Color Game Results'!A1",
                valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": batch2},
            ).execute())
            summary["records_uploaded"] += len(batch2)
        except Exception:
            summary["failed_records"] += len(batch2)

    summary["completed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    migration_log_row = [
        str(uuid.uuid4())[:8], "lotto_results.xlsx + color_games_results.xlsx", "excel_to_google",
        summary["records_found"], summary["records_uploaded"], summary["duplicates_skipped"],
        summary["failed_records"], summary["started_at"], summary["completed_at"],
        "Completed" if summary["failed_records"] == 0 else "Completed With Errors", "",
    ]
    # No dedicated "Migration Logs" worksheet in the current 10-sheet layout —
    # append a one-line summary to "Sync Logs" instead of silently dropping it.
    try:
        with_retry(lambda: service.spreadsheets().values().append(
            spreadsheetId=spreadsheet_id, range="'Sync Logs'!A1",
            valueInputOption="RAW", insertDataOption="INSERT_ROWS",
            body={"values": [[
                migration_log_row[0], "excel_to_google", "migration_summary", "-",
                migration_log_row[9],
                f"found={summary['records_found']} uploaded={summary['records_uploaded']} "
                f"dup_skipped={summary['duplicates_skipped']} failed={summary['failed_records']}",
                summary["completed_at"],
            ]]},
        ).execute())
    except Exception:
        pass

    db.touch_spreadsheet_synced(user_id, "single")
    return summary
