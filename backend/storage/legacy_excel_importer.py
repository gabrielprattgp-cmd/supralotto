"""
legacy_excel_importer.py

Imports older/legacy Lotto and Color Game data (from .xlsx, .csv, or .json
files) into storage/legacy_results.xlsx WITHOUT deleting or overwriting the
original source file or any existing data. Also offers a path to migrate
recognizable legacy rows forward into the live lotto_results.xlsx /
color_games_results.xlsx workbooks (via lotto_excel_storage /
color_games_excel_storage), logging every step.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from openpyxl import load_workbook

from . import excel_manager as em

LEGACY_LOTTO_HEADERS: list[str] = [
    "Legacy ID",
    "Original Game Name",
    "Original Draw Date",
    "Original Draw Time",
    "Original Result",
    "Original Source File",
    "Imported Date",
    "Migration Status",
    "New Record ID",
    "Notes",
]

LEGACY_COLOR_HEADERS: list[str] = [
    "Legacy ID",
    "Original Platform",
    "Original Game Name",
    "Original Round ID",
    "Original Date",
    "Original Time",
    "Original Result",
    "Original Source File",
    "Imported Date",
    "Migration Status",
    "New Record ID",
    "Notes",
]

IMPORT_ERROR_HEADERS: list[str] = [
    "Error ID",
    "Source File",
    "Worksheet",
    "Row Number",
    "Error Type",
    "Error Details",
    "Date Detected",
    "Resolution Status",
    "Notes",
]

MIGRATION_LOG_HEADERS: list[str] = [
    "Migration ID",
    "Source File",
    "Migration Type",
    "Records Found",
    "Records Imported",
    "Duplicates Skipped",
    "Errors Found",
    "Started At",
    "Completed At",
    "Status",
    "Notes",
]

LEGACY_SHEETS: dict[str, list[str]] = {
    "Legacy Lotto Results": LEGACY_LOTTO_HEADERS,
    "Legacy Color Game Results": LEGACY_COLOR_HEADERS,
    "Import Errors": IMPORT_ERROR_HEADERS,
    "Migration Logs": MIGRATION_LOG_HEADERS,
}

LOTTO_GAME_HINTS = [
    "6-42", "6-45", "6-49", "6-55", "6-58", "2d lotto", "3d lotto", "4d lotto",
    "6d lotto", "grand lotto", "ultra lotto", "super lotto", "mega lotto",
]


def _log_error(source_file: str, worksheet: str, row_number: Any, error_type: str, details: str) -> None:
    em.ensure_workbook(em.LEGACY_FILE, LEGACY_SHEETS)
    record = {
        "Error ID": em.generate_id("ERR"),
        "Source File": source_file,
        "Worksheet": worksheet,
        "Row Number": row_number,
        "Error Type": error_type,
        "Error Details": details,
        "Date Detected": em.now_str(),
        "Resolution Status": "Unresolved",
        "Notes": "",
    }
    em.append_row(em.LEGACY_FILE, "Import Errors", IMPORT_ERROR_HEADERS, record)


def _log_migration(
    source_file: str,
    migration_type: str,
    found: int,
    imported: int,
    duplicates: int,
    errors: int,
    started_at: str,
) -> str:
    em.ensure_workbook(em.LEGACY_FILE, LEGACY_SHEETS)
    migration_id = em.generate_id("MIG")
    record = {
        "Migration ID": migration_id,
        "Source File": source_file,
        "Migration Type": migration_type,
        "Records Found": found,
        "Records Imported": imported,
        "Duplicates Skipped": duplicates,
        "Errors Found": errors,
        "Started At": started_at,
        "Completed At": em.now_str(),
        "Status": "Completed" if errors == 0 else "Completed With Errors",
        "Notes": "",
    }
    em.append_row(em.LEGACY_FILE, "Migration Logs", MIGRATION_LOG_HEADERS, record)
    return migration_id


def _looks_like_lotto(row: dict[str, Any]) -> bool:
    game = str(row.get("Game Name") or row.get("game") or row.get("Original Game Name") or "").lower()
    return any(hint in game for hint in LOTTO_GAME_HINTS)


def _read_source_rows(file_path: Path) -> list[dict[str, Any]]:
    """Read a legacy .xlsx / .csv / .json file into a flat list of dicts."""
    suffix = file_path.suffix.lower()
    rows: list[dict[str, Any]] = []

    if suffix in (".xlsx", ".xlsm"):
        wb = load_workbook(file_path, read_only=True, data_only=True)
        for ws in wb.worksheets:
            header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
            if not header_row:
                continue
            headers = [str(h) if h is not None else f"col{i}" for i, h in enumerate(header_row)]
            for r in ws.iter_rows(min_row=2, values_only=True):
                if r is None or all(v is None for v in r):
                    continue
                rows.append({headers[i]: r[i] for i in range(min(len(headers), len(r)))})
        wb.close()
    elif suffix == ".csv":
        with open(file_path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            rows = [dict(r) for r in reader]
    elif suffix == ".json":
        with open(file_path, encoding="utf-8") as f:
            payload = json.load(f)
        rows = payload if isinstance(payload, list) else payload.get("records", [])
    else:
        raise em.ValidationError(f"Unsupported legacy file type: {suffix}")

    return rows


def import_legacy_excel(
    file_path: str,
    migrate_forward: bool = False,
) -> dict[str, Any]:
    """
    Import a legacy .xlsx / .csv / .json file into legacy_results.xlsx.

    The original file is never modified or deleted. Rows are copied as-is
    into "Legacy Lotto Results" or "Legacy Color Game Results" (guessed by
    field names / game name), duplicates are skipped and logged, and
    malformed rows are logged to "Import Errors". A summary row is written
    to "Migration Logs".

    If `migrate_forward` is True, recognizable rows are also inserted into
    the live lotto_results.xlsx / color_games_results.xlsx workbooks via
    the normal save_* functions (which themselves de-duplicate).

    Returns a summary dict.
    """
    from . import lotto_excel_storage, color_games_excel_storage  # local import avoids cycle

    started_at = em.now_str()
    path = Path(file_path)
    if not path.exists():
        raise em.ValidationError(f"Legacy source file not found: {file_path}")

    em.ensure_workbook(em.LEGACY_FILE, LEGACY_SHEETS)
    create_excel_backup_before_migration = True
    if create_excel_backup_before_migration:
        from . import backup_manager
        backup_manager.create_excel_backup(em.LEGACY_FILE)

    try:
        rows = _read_source_rows(path)
    except Exception as exc:
        _log_error(str(path), "N/A", "N/A", "FileReadError", str(exc))
        _log_migration(str(path), "legacy_import", 0, 0, 0, 1, started_at)
        raise em.ExcelStorageError(f"Could not read legacy file: {exc}") from exc

    imported = 0
    duplicates = 0
    errors = 0

    for idx, row in enumerate(rows, start=2):
        try:
            is_lotto = _looks_like_lotto(row)
            legacy_id = em.generate_id("LEG")
            now = em.now_str()

            if is_lotto:
                game = row.get("Game Name") or row.get("game") or row.get("Original Game Name") or ""
                draw_date = row.get("Draw Date") or row.get("date") or row.get("Original Draw Date") or ""
                draw_time = row.get("Draw Time") or row.get("time") or row.get("Original Draw Time") or ""
                result = row.get("Winning Combination") or row.get("result") or row.get("Original Result") or ""

                if not game or not draw_date or not result:
                    raise ValueError("Missing Game Name, Draw Date, or Result")

                new_record_id = ""
                migration_status = "Copied To Legacy"
                if migrate_forward:
                    try:
                        rec = lotto_excel_storage.save_lotto_result({
                            "Game Name": game,
                            "Draw Date": str(draw_date),
                            "Draw Time": str(draw_time),
                            "Winning Combination": str(result),
                            "Source": f"Legacy Import ({path.name})",
                            "Notes": "Migrated from legacy file",
                        })
                        new_record_id = rec["Record ID"]
                        migration_status = "Migrated"
                    except em.ExcelStorageError:
                        duplicates += 1
                        migration_status = "Duplicate Skipped"

                legacy_record = {
                    "Legacy ID": legacy_id,
                    "Original Game Name": str(game),
                    "Original Draw Date": str(draw_date),
                    "Original Draw Time": str(draw_time),
                    "Original Result": str(result),
                    "Original Source File": path.name,
                    "Imported Date": now,
                    "Migration Status": migration_status,
                    "New Record ID": new_record_id,
                    "Notes": "",
                }
                em.append_row(em.LEGACY_FILE, "Legacy Lotto Results", LEGACY_LOTTO_HEADERS, legacy_record)
            else:
                platform = row.get("Platform") or row.get("platform") or row.get("Original Platform") or "Unknown"
                game = row.get("Game Name") or row.get("game") or row.get("Original Game Name") or ""
                round_id = row.get("Round ID") or row.get("round") or row.get("Original Round ID") or ""
                date_ = row.get("Result Date") or row.get("date") or row.get("Original Date") or ""
                time_ = row.get("Result Time") or row.get("time") or row.get("Original Time") or ""
                result = row.get("Winning Color") or row.get("result") or row.get("Original Result") or ""

                if not game or not round_id:
                    raise ValueError("Missing Game Name or Round ID")

                new_record_id = ""
                migration_status = "Copied To Legacy"
                if migrate_forward:
                    try:
                        rec = color_games_excel_storage.save_color_game_result({
                            "Platform": str(platform),
                            "Game Name": str(game),
                            "Round ID": str(round_id),
                            "Result Date": str(date_),
                            "Result Time": str(time_),
                            "Winning Color": result,
                            "Source": f"Legacy Import ({path.name})",
                            "Notes": "Migrated from legacy file",
                        })
                        new_record_id = rec["Record ID"]
                        migration_status = "Migrated"
                    except em.ExcelStorageError:
                        duplicates += 1
                        migration_status = "Duplicate Skipped"

                legacy_record = {
                    "Legacy ID": legacy_id,
                    "Original Platform": str(platform),
                    "Original Game Name": str(game),
                    "Original Round ID": str(round_id),
                    "Original Date": str(date_),
                    "Original Time": str(time_),
                    "Original Result": str(result),
                    "Original Source File": path.name,
                    "Imported Date": now,
                    "Migration Status": migration_status,
                    "New Record ID": new_record_id,
                    "Notes": "",
                }
                em.append_row(em.LEGACY_FILE, "Legacy Color Game Results", LEGACY_COLOR_HEADERS, legacy_record)

            imported += 1
        except Exception as exc:
            errors += 1
            _log_error(path.name, "source", idx, type(exc).__name__, str(exc))

    migration_id = _log_migration(path.name, "legacy_import", len(rows), imported, duplicates, errors, started_at)

    return {
        "migration_id": migration_id,
        "source_file": str(path),
        "records_found": len(rows),
        "records_imported": imported,
        "duplicates_skipped": duplicates,
        "errors_found": errors,
    }
