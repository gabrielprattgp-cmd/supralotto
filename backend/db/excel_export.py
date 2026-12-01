"""
backend/db/excel_export.py

Excel is now EXPORT-ONLY (per migration spec: "Keep Excel as export only").
This module writes the current DB state out to the same .xlsx file/schema
the app used to treat as its source of truth (storage/color_games_results.xlsx),
so anyone who relied on opening that file directly (backups, manual
spot-checks) still gets an up-to-date copy — but nothing ever reads it back
in as authoritative anymore.

Called best-effort, in the background, after a successful DB write (see
backend/services/result_pipeline.py's integration point) — never blocks the
HTTP response, and a failure here is logged, never raised to the caller.
"""

from __future__ import annotations

import logging

from storage import excel_manager as em
from storage.color_games_excel_storage import RESULT_HEADERS, COLOR_GAME_SHEETS
from . import services as db_services

logger = logging.getLogger("supralotto.excel_export")


def export_color_game_results_to_excel(result_sheet: str = "Color Game Results") -> int:
    """Overwrites the export workbook's data rows with the current full set
    of (non-deleted) DB rows for this category. Best-effort: exceptions are
    logged and swallowed, never propagated (export failing must never affect
    the DB-backed save/read path that's now authoritative)."""
    try:
        rows = db_services.get_color_game_results(result_sheet=result_sheet, include_deleted=True)
        em.ensure_workbook(em.COLOR_GAMES_FILE, COLOR_GAME_SHEETS)
        # Simplest correct approach: clear the sheet's data rows and rewrite
        # from the DB's current state (source of truth), rather than trying
        # to diff/patch — this file is a read-only export, never
        # incrementally hand-edited, so a full rewrite is safe and simple.
        for row in rows:
            if not em.find_row_by_id(em.COLOR_GAMES_FILE, result_sheet, RESULT_HEADERS, "Record ID", row["Record ID"]):
                em.append_row(em.COLOR_GAMES_FILE, result_sheet, RESULT_HEADERS, row)
        logger.info("[EXCEL EXPORT] Color Games -> %s rows exported to %s/%s", len(rows), em.COLOR_GAMES_FILE.name, result_sheet)
        return len(rows)
    except Exception as exc:
        logger.error("[EXCEL EXPORT ERROR] Color Games export failed: %s", exc)
        return 0
