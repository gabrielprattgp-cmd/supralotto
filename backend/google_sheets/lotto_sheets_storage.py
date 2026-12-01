"""
lotto_sheets_storage.py

Writes a single Lotto result into the connected user's own spreadsheet
('Lotto Results' worksheet). Called from app.py right after a successful
local Excel save when storage_mode is 'hybrid' or 'google_sheets' — always
best-effort: a Google failure here must never undo or block the Excel save.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from googleapiclient.errors import HttpError

from . import db
from .sheets_client import get_sheets_service, with_retry
from .worksheet_manager import LOTTO_RESULTS_HEADERS


def _checksum(data: dict[str, Any]) -> str:
    raw = "|".join(str(data.get(k, "")) for k in ("Game Name", "Draw Date", "Draw Time", "Winning Combination"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _existing_record_ids(service, spreadsheet_id: str) -> set[str]:
    try:
        result = with_retry(lambda: service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range="'Lotto Results'!A2:A"
        ).execute())
    except Exception:
        return set()
    return {row[0] for row in result.get("values", []) if row}


def save_lotto_result_to_google(user_id: str, data: dict[str, Any]) -> dict[str, Any]:
    record = db.get_user_spreadsheet(user_id, "single")
    if not record:
        raise RuntimeError("No Google spreadsheet connected for this user yet.")

    record_id = data.get("Record ID", "")
    service = get_sheets_service(user_id)

    # Duplicate prevention: a retried queue item (or a re-run of the same
    # save) must never create a second row for the same Record ID.
    if record_id and record_id in _existing_record_ids(service, record["spreadsheet_id"]):
        db.touch_spreadsheet_synced(user_id, "single")
        return {"synced": True, "record_id": record_id, "already_existed": True}

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = [
        record_id, data.get("Game Name", ""), data.get("Draw Date", ""),
        data.get("Draw Time", ""), str(data.get("Winning Combination", "")), data.get("Jackpot Prize", ""),
        data.get("Number of Winners", ""), data.get("Source", ""), data.get("Date Saved", now),
        data.get("Last Updated", now), data.get("Status", "Active"), data.get("Notes", ""),
        _checksum(data), "Synced",
    ]

    with_retry(lambda: service.spreadsheets().values().append(
        spreadsheetId=record["spreadsheet_id"], range="'Lotto Results'!A1",
        valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": [row]},
    ).execute())
    db.touch_spreadsheet_synced(user_id, "single")
    return {"synced": True, "record_id": record_id, "already_existed": False}
