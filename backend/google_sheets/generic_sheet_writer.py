"""
generic_sheet_writer.py

A single generic "write one row to one worksheet, deduped by its first
column" function, used for every worksheet that ISN'T Lotto/Color Game
Results (those two have their own modules — lotto_sheets_storage.py /
color_games_sheets_storage.py — because their row layouts predate this
file). Prediction History, Intelligent Picks, Pattern Summary, and
Strategy Performance all follow the exact same shape (header list already
defined in worksheet_manager.py, first column is always some kind of
stable ID), so one function covers all of them instead of four
near-duplicate modules.
"""

from __future__ import annotations

from typing import Any

from googleapiclient.errors import HttpError

from . import db
from .sheets_client import get_sheets_service, with_retry


def _existing_first_column_values(service, spreadsheet_id: str, worksheet: str) -> set[str]:
    try:
        result = with_retry(lambda: service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=f"'{worksheet}'!A2:A"
        ).execute())
    except Exception:
        return set()
    return {row[0] for row in result.get("values", []) if row}


def write_record_to_google_sheet(
    user_id: str, worksheet: str, headers: list[str], row_dict: dict[str, Any], dedupe_id: str,
) -> dict[str, Any]:
    """
    Append one row to `worksheet` (must be one of REQUIRED_WORKSHEETS),
    built from `headers` in order, pulling values from `row_dict` by
    header name. `dedupe_id` is the value that would land in column A —
    if it's already present in that worksheet, this is a no-op (returns
    already_existed=True) so a retried queue item never creates a
    duplicate row.
    """
    record = db.get_user_spreadsheet(user_id, "single")
    if not record:
        raise RuntimeError("No Google spreadsheet connected for this user yet.")

    service = get_sheets_service(user_id)
    if dedupe_id and dedupe_id in _existing_first_column_values(service, record["spreadsheet_id"], worksheet):
        db.touch_spreadsheet_synced(user_id, "single")
        return {"synced": True, "record_id": dedupe_id, "already_existed": True}

    row = [str(row_dict.get(h, "")) for h in headers]
    with_retry(lambda: service.spreadsheets().values().append(
        spreadsheetId=record["spreadsheet_id"], range=f"'{worksheet}'!A1",
        valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": [row]},
    ).execute())
    db.touch_spreadsheet_synced(user_id, "single")
    return {"synced": True, "record_id": dedupe_id, "already_existed": False}
