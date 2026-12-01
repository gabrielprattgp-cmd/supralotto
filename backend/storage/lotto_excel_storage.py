"""
lotto_excel_storage.py

CRUD operations for Lotto draw results, backed by
storage/lotto_results.xlsx. One worksheet per game.
"""

from __future__ import annotations

from typing import Any, Optional

from . import excel_manager as em

LOTTO_HEADERS: list[str] = [
    "Record ID",
    "Game Name",
    "Draw Date",
    "Draw Time",
    "Winning Combination",
    "Jackpot Prize",
    "Number of Winners",
    "Source",
    "Date Saved",
    "Last Updated",
    "Status",
    "Notes",
]

LOTTO_GAMES: list[str] = [
    "6-42",
    "6-45",
    "6-49",
    "6-55",
    "6-58",
    "2D Lotto",
    "3D Lotto",
    "4D Lotto",
    "6D Lotto",
    "Grand Lotto",
    "Ultra Lotto",
    "Super Lotto",
    "Mega Lotto",
]

LOTTO_SHEETS: dict[str, list[str]] = {game: LOTTO_HEADERS for game in LOTTO_GAMES}

_REQUIRED_FIELDS = ["Game Name", "Draw Date", "Winning Combination"]
_DUP_KEYS = ["Game Name", "Draw Date", "Draw Time", "Winning Combination"]


def _sheet_for_game(game_name: str) -> str:
    for g in LOTTO_GAMES:
        if g.lower() == str(game_name).strip().lower():
            return g
    raise em.ValidationError(
        f"Unknown Lotto game '{game_name}'. Must be one of: {', '.join(LOTTO_GAMES)}"
    )


def save_lotto_result(data: dict[str, Any]) -> dict[str, Any]:
    """
    Save (append) a Lotto draw result. Prevents duplicates using
    Game Name + Draw Date + Draw Time + Winning Combination.

    Required keys in `data`: Game Name, Draw Date, Winning Combination.
    Optional: Draw Time, Jackpot Prize, Number of Winners, Source, Notes, Status.

    Returns the stored record (including generated Record ID).
    """
    em.validate_required_columns(data, _REQUIRED_FIELDS)
    sheet = _sheet_for_game(data["Game Name"])
    em.ensure_workbook(em.LOTTO_FILE, LOTTO_SHEETS)

    key_values = {k: data.get(k, "") for k in _DUP_KEYS}
    key_values["Game Name"] = sheet
    if em.row_exists(em.LOTTO_FILE, sheet, LOTTO_HEADERS, _DUP_KEYS, key_values):
        raise em.ExcelStorageError(
            "Duplicate result: this Game Name + Draw Date + Draw Time + "
            "Winning Combination already exists."
        )

    now = em.now_str()
    record = {
        "Record ID": em.generate_id("LOT"),
        "Game Name": sheet,
        "Draw Date": str(data.get("Draw Date", "")),
        "Draw Time": str(data.get("Draw Time", "")),
        "Winning Combination": str(data.get("Winning Combination", "")),
        "Jackpot Prize": data.get("Jackpot Prize", ""),
        "Number of Winners": data.get("Number of Winners", ""),
        "Source": data.get("Source", "Manual Entry"),
        "Date Saved": now,
        "Last Updated": now,
        "Status": data.get("Status", "Active"),
        "Notes": data.get("Notes", ""),
    }
    em.append_row(em.LOTTO_FILE, sheet, LOTTO_HEADERS, record)
    em.sort_sheet_by_column(em.LOTTO_FILE, sheet, LOTTO_HEADERS, "Draw Date", descending=True)
    return record


def get_lotto_results(
    game_name: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_deleted: bool = False,
) -> list[dict[str, Any]]:
    """Read Lotto results, optionally filtered by game and/or date range (YYYY-MM-DD strings)."""
    em.ensure_workbook(em.LOTTO_FILE, LOTTO_SHEETS)
    games = [_sheet_for_game(game_name)] if game_name else LOTTO_GAMES
    results: list[dict[str, Any]] = []
    for g in games:
        rows = em.read_rows(em.LOTTO_FILE, g, LOTTO_HEADERS)
        for row in rows:
            if not include_deleted and row.get("Status") == "Deleted":
                continue
            d = str(row.get("Draw Date", ""))
            if start_date and d < start_date:
                continue
            if end_date and d > end_date:
                continue
            results.append(row)
    results.sort(key=lambda r: str(r.get("Draw Date", "")), reverse=True)
    return results


def update_lotto_result(record_id: str, updates: dict[str, Any], game_name: Optional[str] = None) -> bool:
    """Update an existing Lotto record by Record ID. Stamps Last Updated automatically."""
    updates = dict(updates)
    updates["Last Updated"] = em.now_str()
    games = [_sheet_for_game(game_name)] if game_name else LOTTO_GAMES
    for g in games:
        if em.find_row_by_id(em.LOTTO_FILE, g, LOTTO_HEADERS, "Record ID", record_id):
            return em.update_row(em.LOTTO_FILE, g, LOTTO_HEADERS, "Record ID", record_id, updates)
    return False


def delete_lotto_result(record_id: str, game_name: Optional[str] = None, soft_delete: bool = True) -> bool:
    """Soft-delete (Status -> Deleted) a Lotto record. Hard delete is intentionally not implemented."""
    if not soft_delete:
        raise NotImplementedError("Hard deletion is disabled to protect historical records; use soft_delete=True.")
    games = [_sheet_for_game(game_name)] if game_name else LOTTO_GAMES
    for g in games:
        if em.find_row_by_id(em.LOTTO_FILE, g, LOTTO_HEADERS, "Record ID", record_id):
            return em.soft_delete_row(em.LOTTO_FILE, g, LOTTO_HEADERS, "Record ID", record_id)
    return False
