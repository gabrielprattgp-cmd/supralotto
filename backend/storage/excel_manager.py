"""
excel_manager.py

Low-level, safe Excel (.xlsx) read/write engine shared by every storage
module in the `storage` package. Nothing in this file is game-specific —
it only knows how to safely create workbooks/worksheets, append rows,
update rows, and read rows back out, using openpyxl.

Design goals (per project requirements):
    * Never overwrite an entire workbook when adding a single record.
    * Always close workbooks after every operation.
    * Use a lightweight file lock to avoid two processes writing at once.
    * If the target .xlsx is open in Microsoft Excel (which locks the file
      on Windows), fail with a clear, actionable error instead of crashing
      or silently corrupting data.
    * If a write fails partway through, never lose the in-memory record —
      dump it to a timestamped ``*.recovery.json`` file next to the
      workbook so it can be replayed later.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.worksheet.worksheet import Worksheet

# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

# The "storage" package doubles as the /storage data folder requested in
# the spec: the .xlsx workbooks live right alongside the .py modules that
# manage them, UNLESS SUPRALOTTO_DATA_DIR is set — which it must be on any
# host whose default filesystem is ephemeral (Render/Railway without an
# attached persistent Disk wipe everything outside the mounted disk path on
# every restart/redeploy, INCLUDING the Google Sheets connection SQLite db
# at google_sheets/../storage/oauth/app.db, which lives under this same
# STORAGE_DIR). Point SUPRALOTTO_DATA_DIR at your platform's persistent
# disk mount (e.g. Render Disk mounted at /var/data) to survive restarts;
# left unset, behavior is unchanged from before (repo-local folder — fine
# for local dev, NOT fine for a production container without a disk).
_env_data_dir = os.environ.get("SUPRALOTTO_DATA_DIR")
_cloudflare_d1 = os.environ.get("SUPRALOTTO_D1", "").strip() == "1"
STORAGE_DIR = Path(_env_data_dir).resolve() if _env_data_dir else Path(__file__).resolve().parent
if not _cloudflare_d1:
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
BACKUP_DIR = STORAGE_DIR / "backups"
RECOVERY_DIR = STORAGE_DIR / "recovery"
LOG_DIR = STORAGE_DIR / "logs"

LOTTO_FILE = STORAGE_DIR / "lotto_results.xlsx"
COLOR_GAMES_FILE = STORAGE_DIR / "color_games_results.xlsx"
LEGACY_FILE = STORAGE_DIR / "legacy_results.xlsx"

if not _cloudflare_d1:
    for _d in (STORAGE_DIR, BACKUP_DIR, RECOVERY_DIR, LOG_DIR):
        _d.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------

logger = logging.getLogger("supralotto.storage")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    if not _cloudflare_d1:
        _fh = logging.FileHandler(LOG_DIR / "storage.log", encoding="utf-8")
        _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(_fh)
    _sh = logging.StreamHandler()
    _sh.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    logger.addHandler(_sh)


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class ExcelStorageError(Exception):
    """Base class for all storage errors."""


class ExcelFileLockedError(ExcelStorageError):
    """Raised when the target workbook is open in Excel (or another process)."""


class ValidationError(ExcelStorageError):
    """Raised when required columns/values are missing or invalid."""


# --------------------------------------------------------------------------
# Simple cross-platform file lock (sidecar .lock file, retry with timeout)
# --------------------------------------------------------------------------

@contextmanager
def _file_lock(path: Path, timeout: float = 10.0, poll: float = 0.1) -> Iterator[None]:
    lock_path = path.with_suffix(path.suffix + ".lock")
    start = time.time()
    fd = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            break
        except FileExistsError:
            if time.time() - start > timeout:
                raise ExcelStorageError(
                    f"Could not acquire lock for {path.name} within {timeout}s. "
                    "Another save may be in progress."
                )
            time.sleep(poll)
    try:
        yield
    finally:
        try:
            if fd is not None:
                os.close(fd)
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


# --------------------------------------------------------------------------
# ID generation
# --------------------------------------------------------------------------

def generate_id(prefix: str) -> str:
    """Generate a short, unique, sortable record ID e.g. LOT-20260714193000-ab12cd."""
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    suffix = uuid.uuid4().hex[:6]
    return f"{prefix}-{ts}-{suffix}"


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------

_HEADER_FILL = PatternFill(start_color="0038A8", end_color="0038A8", fill_type="solid")
_HEADER_FONT = Font(color="FCD116", bold=True, size=11)


def _apply_sheet_formatting(ws: Worksheet, headers: list[str]) -> None:
    """Header styling, frozen header row, autofilter, column widths, table."""
    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    ws.freeze_panes = "A2"

    last_col_letter = get_column_letter(len(headers))
    last_row = max(ws.max_row, 1)
    ws.auto_filter.ref = f"A1:{last_col_letter}{last_row}"

    for col_idx, header in enumerate(headers, start=1):
        width = max(14, min(40, len(header) + 4))
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    # Excel Table object (only when there is at least the header row).
    table_name = "".join(c for c in ws.title if c.isalnum()) or "Table"
    table_ref = f"A1:{last_col_letter}{max(last_row, 2)}"
    try:
        # Remove any pre-existing table with the same name before re-adding
        if hasattr(ws, "tables") and table_name in ws.tables:
            del ws.tables[table_name]
        tbl = Table(displayName=f"T{table_name[:28]}", ref=table_ref)
        tbl.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium9", showRowStripes=True, showFirstColumn=False
        )
        ws.add_table(tbl)
    except Exception as exc:  # pragma: no cover - formatting is best-effort
        logger.warning("Could not apply table style to %s: %s", ws.title, exc)


def _refresh_table_ref(ws: Worksheet, headers: list[str]) -> None:
    """Expand the table/filter ref after appending rows."""
    last_col_letter = get_column_letter(len(headers))
    last_row = max(ws.max_row, 2)
    ws.auto_filter.ref = f"A1:{last_col_letter}{last_row}"
    if hasattr(ws, "tables"):
        for tbl in list(ws.tables.values()):
            tbl.ref = f"A1:{last_col_letter}{last_row}"


# --------------------------------------------------------------------------
# Workbook lifecycle
# --------------------------------------------------------------------------

def _safe_load_or_create(path: Path) -> Workbook:
    if path.exists():
        try:
            return load_workbook(path)
        except PermissionError as exc:
            raise ExcelFileLockedError(
                f"'{path.name}' appears to be open in Excel. Please close it and try again."
            ) from exc
        except Exception as exc:
            raise ExcelStorageError(f"Could not open '{path.name}': {exc}") from exc
    return Workbook()


def ensure_workbook(path: Path, sheets: dict[str, list[str]]) -> None:
    """
    Create the workbook (and any missing worksheets/headers) if they don't
    already exist. Never touches existing data rows.
    """
    with _file_lock(path):
        is_new = not path.exists()
        wb = _safe_load_or_create(path)

        if is_new:
            # Remove the default blank sheet openpyxl creates
            default = wb.active
            if default is not None and default.title == "Sheet":
                wb.remove(default)

        changed = is_new
        for sheet_name, headers in sheets.items():
            if sheet_name not in wb.sheetnames:
                ws = wb.create_sheet(sheet_name)
                _apply_sheet_formatting(ws, headers)
                changed = True
            else:
                ws = wb[sheet_name]
                existing_headers = [c.value for c in ws[1]] if ws.max_row >= 1 else []
                if not existing_headers or existing_headers[: len(headers)] != headers:
                    # Only (re)write header row if it's empty or missing —
                    # never touch data rows.
                    if ws.max_row <= 1:
                        _apply_sheet_formatting(ws, headers)
                        changed = True

        if changed:
            _save_with_recovery(wb, path)
        else:
            wb.close()
    logger.info("ensure_workbook OK: %s", path.name)


def _save_with_recovery(wb: Workbook, path: Path, recovery_payload: dict | None = None) -> None:
    """Save a workbook; on failure, dump payload/state to a recovery file instead of raising silently."""
    try:
        wb.save(path)
    except PermissionError as exc:
        _write_recovery_file(path, recovery_payload, reason="PermissionError: file likely open in Excel")
        raise ExcelFileLockedError(
            f"'{path.name}' is open in Excel (or another program). "
            "Close the file and try again. Your data was NOT lost — "
            "it has been saved to a recovery file in storage_data/recovery/."
        ) from exc
    except Exception as exc:
        _write_recovery_file(path, recovery_payload, reason=str(exc))
        raise ExcelStorageError(
            f"Failed to save '{path.name}': {exc}. Data preserved in a recovery file."
        ) from exc
    finally:
        try:
            wb.close()
        except Exception:
            pass


def _write_recovery_file(path: Path, payload: dict | None, reason: str) -> Path | None:
    if payload is None:
        return None
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    recovery_path = RECOVERY_DIR / f"{path.stem}_{ts}.recovery.json"
    try:
        with open(recovery_path, "w", encoding="utf-8") as f:
            json.dump({"target_file": str(path), "reason": reason, "record": payload}, f, indent=2, default=str)
        logger.error("Write failed for %s (%s). Payload saved to %s", path.name, reason, recovery_path)
    except Exception as exc:  # pragma: no cover
        logger.critical("Could not even write recovery file: %s", exc)
        return None
    return recovery_path


# --------------------------------------------------------------------------
# Generic CRUD helpers used by lotto / color-games / legacy modules
# --------------------------------------------------------------------------

def append_row(path: Path, sheet: str, headers: list[str], row: dict[str, Any]) -> None:
    """Append a single record (dict keyed by header name) to a sheet."""
    for col in headers:
        if col not in row:
            row[col] = ""
    with _file_lock(path):
        wb = _safe_load_or_create(path)
        if sheet not in wb.sheetnames:
            ws = wb.create_sheet(sheet)
            _apply_sheet_formatting(ws, headers)
        ws = wb[sheet]
        values = [row.get(h, "") for h in headers]
        ws.append(values)
        # Winning-number / text-preserving columns: force text format on the row just written
        for idx, h in enumerate(headers, start=1):
            if _is_text_preserve_column(h):
                ws.cell(row=ws.max_row, column=idx).number_format = "@"
        _refresh_table_ref(ws, headers)
        _save_with_recovery(wb, path, recovery_payload=row)
    logger.info("Appended row to %s/%s: %s", path.name, sheet, row.get(headers[0]))


def _is_text_preserve_column(header: str) -> bool:
    h = header.lower()
    return "combination" in h or "winning number" in h or "round id" in h or "record id" in h or "legacy id" in h or "prediction id" in h or "error id" in h or "migration id" in h


def read_rows(path: Path, sheet: str, headers: list[str]) -> list[dict[str, Any]]:
    """Read all data rows (excluding header) from a sheet as list of dicts."""
    if not path.exists():
        return []
    with _file_lock(path):
        wb = _safe_load_or_create(path)
        if sheet not in wb.sheetnames:
            wb.close()
            return []
        ws = wb[sheet]
        rows = []
        for row_cells in ws.iter_rows(min_row=2, values_only=True):
            if row_cells is None or all(v is None or v == "" for v in row_cells):
                continue
            record = {headers[i]: row_cells[i] if i < len(row_cells) else "" for i in range(len(headers))}
            rows.append(record)
        wb.close()
    return rows


def find_row_by_id(path: Path, sheet: str, headers: list[str], id_column: str, id_value: str) -> dict[str, Any] | None:
    for row in read_rows(path, sheet, headers):
        if str(row.get(id_column, "")) == str(id_value):
            return row
    return None


def update_row(
    path: Path,
    sheet: str,
    headers: list[str],
    id_column: str,
    id_value: str,
    updates: dict[str, Any],
) -> bool:
    """Update fields on the row matching id_column == id_value. Returns True if a row was updated."""
    with _file_lock(path):
        wb = _safe_load_or_create(path)
        if sheet not in wb.sheetnames:
            wb.close()
            return False
        ws = wb[sheet]
        id_col_idx = headers.index(id_column) + 1
        found = False
        for r in range(2, ws.max_row + 1):
            cell_val = ws.cell(row=r, column=id_col_idx).value
            if str(cell_val) == str(id_value):
                for key, val in updates.items():
                    if key in headers:
                        c_idx = headers.index(key) + 1
                        ws.cell(row=r, column=c_idx, value=val)
                        if _is_text_preserve_column(key):
                            ws.cell(row=r, column=c_idx).number_format = "@"
                found = True
                break
        if found:
            _refresh_table_ref(ws, headers)
            _save_with_recovery(wb, path, recovery_payload={"id": id_value, **updates})
        else:
            wb.close()
    if found:
        logger.info("Updated row %s in %s/%s", id_value, path.name, sheet)
    return found


def soft_delete_row(path: Path, sheet: str, headers: list[str], id_column: str, id_value: str) -> bool:
    """Set Status = 'Deleted' instead of removing the row."""
    return update_row(path, sheet, headers, id_column, id_value, {"Status": "Deleted", "Last Updated": now_str()})


def row_exists(path: Path, sheet: str, headers: list[str], key_columns: list[str], key_values: dict[str, Any]) -> bool:
    """Duplicate check across one or more key columns (case-insensitive string compare)."""
    for row in read_rows(path, sheet, headers):
        if row.get("Status") == "Deleted":
            continue
        if all(str(row.get(k, "")).strip().lower() == str(key_values.get(k, "")).strip().lower() for k in key_columns):
            return True
    return False


def sort_sheet_by_column(path: Path, sheet: str, headers: list[str], sort_column: str, descending: bool = True) -> None:
    """Re-sort all data rows by a column (e.g. Draw Date), newest first."""
    with _file_lock(path):
        wb = _safe_load_or_create(path)
        if sheet not in wb.sheetnames:
            wb.close()
            return
        ws = wb[sheet]
        data = list(ws.iter_rows(min_row=2, values_only=True))
        data = [r for r in data if r and any(v not in (None, "") for v in r)]
        if not data:
            wb.close()
            return
        sort_idx = headers.index(sort_column)
        data.sort(key=lambda r: (r[sort_idx] is None, r[sort_idx]), reverse=descending)
        # Clear existing data rows
        for r in range(ws.max_row, 1, -1):
            ws.delete_rows(r)
        for row in data:
            ws.append(list(row))
            for idx, h in enumerate(headers, start=1):
                if _is_text_preserve_column(h):
                    ws.cell(row=ws.max_row, column=idx).number_format = "@"
        _refresh_table_ref(ws, headers)
        _save_with_recovery(wb, path)
    logger.info("Sorted %s/%s by %s", path.name, sheet, sort_column)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def validate_required_columns(data: dict[str, Any], required: Iterable[str]) -> None:
    missing = [c for c in required if not str(data.get(c, "")).strip()]
    if missing:
        raise ValidationError(f"Missing required field(s): {', '.join(missing)}")


# --------------------------------------------------------------------------
# Global init / validation entry points (used by storage/__init__.py)
# --------------------------------------------------------------------------

def initialize_excel_storage() -> dict[str, str]:
    """
    Create /storage_data and all three workbooks (with all worksheets and
    headers) if they do not already exist. Safe to call repeatedly.
    """
    from . import lotto_excel_storage, color_games_excel_storage, legacy_excel_importer

    ensure_workbook(LOTTO_FILE, lotto_excel_storage.LOTTO_SHEETS)
    ensure_workbook(COLOR_GAMES_FILE, color_games_excel_storage.COLOR_GAME_SHEETS)
    ensure_workbook(LEGACY_FILE, legacy_excel_importer.LEGACY_SHEETS)
    logger.info("Excel storage initialized at %s", STORAGE_DIR)
    return {
        "storage_dir": str(STORAGE_DIR),
        "lotto_file": str(LOTTO_FILE),
        "color_games_file": str(COLOR_GAMES_FILE),
        "legacy_file": str(LEGACY_FILE),
    }


def validate_excel_files() -> dict[str, Any]:
    """Check that all three workbooks exist, open cleanly, and have expected sheets."""
    from . import lotto_excel_storage, color_games_excel_storage, legacy_excel_importer

    report: dict[str, Any] = {"ok": True, "files": {}}
    checks = [
        (LOTTO_FILE, lotto_excel_storage.LOTTO_SHEETS),
        (COLOR_GAMES_FILE, color_games_excel_storage.COLOR_GAME_SHEETS),
        (LEGACY_FILE, legacy_excel_importer.LEGACY_SHEETS),
    ]
    for path, expected_sheets in checks:
        entry: dict[str, Any] = {"exists": path.exists(), "missing_sheets": [], "error": None}
        if path.exists():
            try:
                wb = load_workbook(path, read_only=True)
                entry["missing_sheets"] = [s for s in expected_sheets if s not in wb.sheetnames]
                wb.close()
            except Exception as exc:
                entry["error"] = str(exc)
                report["ok"] = False
        else:
            report["ok"] = False
        if entry["missing_sheets"]:
            report["ok"] = False
        report["files"][path.name] = entry
    return report
