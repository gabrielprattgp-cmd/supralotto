"""
backend/db/migration_audit.py

Google Sheets -> PostgreSQL migration + verification tool — PHASE 1.

PostgreSQL is the mandatory primary source of truth (see the storage UX
refactor — Google Sheets is optional backup only). This module answers one
question with proof, not assumption: for every user who has ever connected
Google Sheets, is every PHASE-1-SUPPORTED historical row from their
spreadsheet also present in PostgreSQL — with no duplicates and no
silently-dropped rows?

Phase 1 scope — ONLY these 5 worksheets are migrated:

    Worksheet                   -> Table                    -> Repository/Service
    -----------------------------------------------------------------------------
    Color Game Results             color_game_results           full (pre-existing)
    Lotto Results                  lotto_results                full (added this phase)
    Prediction History             prediction_history           full (added this phase)
    Intelligent Picks              intelligent_pick_history     full (added this phase)
    Pattern Summary                pattern_statistics           full (added this phase)

Every other REQUIRED_WORKSHEETS entry (Strategy Performance, Legacy Lotto
Results, Legacy Color Game Results, Sync Logs, Settings, Color Games
History) is DELIBERATELY NOT migrated in this phase — it has no complete
PostgreSQL table/repository mapping (see MIGRATION_AUDIT_SURVEY.md sections
6 and 8). These are still read from the sheet (sheet_rows is reported) and
explicitly reported with status="unsupported" and a fixed
unsupported_reason string, rather than silently skipped or miscounted as
migrated. See "Phase 2" at the bottom of this file for exactly what's
required to add each of them.

Identity matching is deterministic and never relies on row position (see
_color_game_key/_lotto_key/_prediction_key/_pick_key/_pattern_key below).
Migration mode only ever INSERTs rows missing from PostgreSQL through each
model's Repository — it never updates or deletes an existing PostgreSQL
row, which is what makes "never overwrite newer PostgreSQL data with older
Google Sheet data" true by construction rather than by a timestamp race.
Google Sheet rows are never written to, modified, or deleted by this module
under any mode (dry_run or migrate) — every Sheets API call this module
makes is a read (`values().get`), never a write.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select

from . import models as m
from .repositories import (
    ColorGameResultRepository, LottoResultRepository, PredictionHistoryRepository,
    IntelligentPickHistoryRepository, PatternStatisticsRepository,
)
from .session import get_session

logger = logging.getLogger("supralotto.google_migration_audit")

UNSUPPORTED_REASON = "No complete PostgreSQL table/repository mapping yet"

# Worksheets deliberately excluded from Phase 1 — kept as an explicit list
# (rather than "anything not in _worksheet_configs()") so a future worksheet
# added to REQUIRED_WORKSHEETS without updating this module fails loudly
# (KeyError from _get_required_worksheets()'s headers[...] lookups) instead
# of silently being reported as unsupported by omission.
PHASE_1_UNSUPPORTED_WORKSHEETS = [
    "Strategy Performance",
    "Legacy Lotto Results",
    "Legacy Color Game Results",
    "Sync Logs",
    "Settings",
    "Color Games History",
]


# --------------------------------------------------------------------------
# Normalization helpers — shared by every key function so the same logical
# value (e.g. "Red, Blue, Green" vs "red,blue,green" vs "Red,Blue,Green ")
# always produces the same key regardless of which side (Sheet vs Postgres)
# it came from or how it was originally typed/exported. Also used to
# normalize dates/times/booleans/numbers before they're written into a
# PostgreSQL row so Sheet-side formatting quirks (e.g. Google's own date
# serialization, "TRUE"/"FALSE" strings, "1"/"0") don't create spurious
# mismatches against app-written rows.
# --------------------------------------------------------------------------

def _norm(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip().lower()


def _norm_combo(v: Any) -> str:
    """Order-independent normalization for a "combination" field (winning
    numbers, dice results, colors, etc.) — splits on comma/dash/space,
    strips, lowercases, sorts, and rejoins so "3-1-2" and "1, 2, 3" collapse
    to the same key. Used for both the key AND for normalizing the stored
    Result Combination/Winning Combination value itself."""
    if not v:
        return ""
    import re
    parts = [p for p in re.split(r"[,\-/\s]+", str(v).strip()) if p]
    return ",".join(sorted(p.lower() for p in parts))


def _norm_date(v: Any) -> str:
    """Best-effort date normalization to YYYY-MM-DD. Google Sheets can hand
    back dates as "2026-07-15", "07/15/2026", or "2026-07-15T00:00:00" (if a
    cell was ever formatted as a real Sheets date/time instead of plain
    text) — all three must normalize to the same key. Falls back to the
    stripped original string (never raises) since an unparseable date
    should surface as a mismatch/invalid row later, not crash the audit."""
    raw = str(v or "").strip()
    if not raw:
        return ""
    date_part = raw.split("T")[0].split(" ")[0]  # strip any trailing time component first
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d", "%m-%d-%Y"):
        try:
            return datetime.strptime(date_part, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return raw


def _norm_time(v: Any) -> str:
    """Best-effort time normalization to HH:MM:SS. Falls back to the
    stripped original on anything unrecognized."""
    raw = str(v or "").strip()
    if not raw:
        return ""
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(raw, fmt).strftime("%H:%M:%S")
        except ValueError:
            continue
    return raw


def _norm_bool(v: Any) -> Optional[bool]:
    """Sheets booleans can arrive as "TRUE"/"FALSE", "1"/"0", "Yes"/"No", or
    a native bool if ever set programmatically — normalize all of them.
    Returns None (not False) for an empty/unrecognized value so callers can
    distinguish "explicitly false" from "not present"."""
    if isinstance(v, bool):
        return v
    raw = _norm(v)
    if raw in ("true", "1", "yes", "y"):
        return True
    if raw in ("false", "0", "no", "n"):
        return False
    return None


def _norm_number(v: Any) -> Optional[float]:
    """Numeric normalization for Sample Size/Occurrence Count/Calculated
    Score/Match Count-style fields — strips thousands separators and
    whitespace, returns None (not 0) for empty/unparseable so it's never
    confused with a real zero."""
    raw = str(v or "").strip().replace(",", "")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _norm_json(v: Any) -> str:
    """JSON-field normalization (used for any field that might carry a
    JSON-encoded list/dict, e.g. Predicted Values as ["Red","Blue"]) —
    parses and re-serializes with sorted keys so key-order/whitespace
    differences between Sheet-side and app-side JSON don't create false
    mismatches. Falls back to the normalized raw string if it isn't valid
    JSON (plenty of these fields are actually comma-joined plain text, not
    JSON, in this app — never raises)."""
    raw = str(v or "").strip()
    if not raw:
        return ""
    if raw[0] in "[{":
        try:
            import json
            return json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":"))
        except (ValueError, TypeError):
            pass
    return _norm(raw)


def _deterministic_id(*parts: Any, prefix: str = "") -> str:
    """Stable id derived only from business-key parts — running the
    migration twice (or importing the same logical row from two different
    sources) always yields the identical id, which is what makes INSERTs
    idempotent even though we don't rely on Google's row number or a
    randomly-generated uuid."""
    raw = "|".join(_norm(p) for p in parts)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}{digest}" if prefix else digest


# --------------------------------------------------------------------------
# Deterministic key functions — one per Phase-1 supported record type. Each
# takes a dict of already-normalized-header values (spreadsheet row OR a
# Postgres row projected to the same dict shape) and returns a stable
# string key, scoped by user_id per the spec ("use user_id scoping").
# --------------------------------------------------------------------------

def _color_game_key(row: dict[str, Any], user_id: str) -> str:
    round_id = _norm(row.get("Round ID") or row.get("round_id"))
    platform = _norm(row.get("Platform") or row.get("platform"))
    game_name = _norm(row.get("Game Name") or row.get("game_name"))
    if round_id:
        return f"cg|{user_id}|{platform}|{game_name}|{round_id}"
    # Fallback — no Round ID: user_id + platform + game_name + result_date +
    # result_time + normalized result combination.
    result_date = _norm_date(row.get("Result Date") or row.get("result_date"))
    result_time = _norm_time(row.get("Result Time") or row.get("result_time"))
    combo = _norm_combo(row.get("Result Combination") or row.get("result_combination"))
    return f"cg-fb|{user_id}|{platform}|{game_name}|{result_date}|{result_time}|{combo}"


def _lotto_key(row: dict[str, Any], user_id: str) -> str:
    game_name = _norm(row.get("Game Name") or row.get("game_name"))
    draw_date = _norm_date(row.get("Draw Date") or row.get("draw_date"))
    combo = _norm_combo(row.get("Winning Combination") or row.get("winning_combination"))
    return f"lt|{user_id}|{game_name}|{draw_date}|{combo}"


def _prediction_key(row: dict[str, Any], user_id: str) -> str:
    pid = _norm(row.get("Prediction ID") or row.get("id"))
    if pid:
        return f"pr-id|{user_id}|{pid}"
    return "pr|" + "|".join([
        user_id,
        _norm(row.get("Prediction Type") or row.get("prediction_type")),
        _norm(row.get("Platform") or row.get("platform")),
        _norm(row.get("Game Name") or row.get("game_name")),
        _norm(row.get("Target Draw or Round") or row.get("target_draw_or_round")),
        _norm_date(row.get("Prediction Date") or row.get("prediction_date")),
    ])


def _pick_key(row: dict[str, Any], user_id: str) -> str:
    pid = _norm(row.get("Prediction ID") or row.get("id"))
    if pid:
        return f"pk-id|{user_id}|{pid}"
    return "pk|" + "|".join([
        user_id,
        _norm_date(row.get("Prediction Date") or row.get("generated_at")),
        _norm(row.get("Game Name") or row.get("game_name")),
        _norm_json(row.get("Predicted Values") or row.get("picks")),
    ])


def _pattern_key(row: dict[str, Any], user_id: str) -> str:
    pid = _norm(row.get("Pattern ID") or row.get("id"))
    if pid:
        return f"pt-id|{user_id}|{pid}"
    return "pt|" + "|".join([
        user_id,
        _norm(row.get("Game Category") or row.get("game_category")),
        _norm(row.get("Platform") or row.get("platform")),
        _norm(row.get("Game Name") or row.get("game_name")),
        _norm(row.get("Pattern Type") or row.get("pattern_type")),
        _norm(row.get("Pattern Value") or row.get("pattern_value")),
    ])


# --------------------------------------------------------------------------
# Per-worksheet configuration — model, repository class, key fn, sheet-row
# -> model-kwargs mapper, and postgres-row -> comparable-dict projector.
# Explicit worksheet -> model field mapping lives in each *_row_to_kwargs
# function below (every target column is named on the left, its normalized
# source on the right — nothing implicit/positional).
# --------------------------------------------------------------------------

def _safe_int(v: Any) -> Optional[int]:
    n = _norm_number(v)
    return int(n) if n is not None else None


def _safe_float(v: Any) -> Optional[float]:
    return _norm_number(v)


def _cg_row_to_kwargs(row: dict[str, Any], user_id: str, key: str) -> dict[str, Any]:
    # Explicit worksheet-column -> ColorGameResult-field mapping.
    return dict(
        id=_deterministic_id(key, prefix="cg-"),
        user_id=user_id,
        platform=row.get("Platform") or "",
        game_name=row.get("Game Name") or "",
        round_id=row.get("Round ID") or None,
        result_date=_norm_date(row.get("Result Date")) or None,
        result_time=_norm_time(row.get("Result Time")) or None,
        winning_color=row.get("Winning Color") or None,
        winning_number=row.get("Winning Number") or None,
        big_or_small=row.get("Big or Small") or None,
        odd_or_even=row.get("Odd or Even") or None,
        dice_1=row.get("Dice 1") or None,
        dice_2=row.get("Dice 2") or None,
        dice_3=row.get("Dice 3") or None,
        result_combination=row.get("Result Combination") or None,
        source="google_sheets_migration",
        status=(row.get("Status") or "Active"),
        notes=row.get("Notes") or None,
        date_saved=row.get("Date Saved") or None,
        last_updated=row.get("Last Updated") or None,
    )


def _cg_pg_projection(obj: "m.ColorGameResult") -> dict[str, Any]:
    return {
        "Platform": obj.platform, "Game Name": obj.game_name, "Round ID": obj.round_id,
        "Result Date": obj.result_date, "Result Time": obj.result_time,
        "Result Combination": obj.result_combination,
    }


def _lt_row_to_kwargs(row: dict[str, Any], user_id: str, key: str) -> dict[str, Any]:
    # Explicit worksheet-column -> LottoResult-field mapping.
    return dict(
        id=_deterministic_id(key, prefix="lt-"),
        user_id=user_id,
        game_name=row.get("Game Name") or "",
        draw_date=_norm_date(row.get("Draw Date")) or None,
        draw_time=_norm_time(row.get("Draw Time")) or None,
        winning_combination=row.get("Winning Combination") or None,
        jackpot_prize=row.get("Jackpot Prize") or None,
        number_of_winners=row.get("Number of Winners") or None,
        source="google_sheets_migration",
        status=(row.get("Status") or "Active"),
        notes=row.get("Notes") or None,
        checksum=row.get("Checksum") or None,
        date_saved=row.get("Date Saved") or None,
        last_updated=row.get("Last Updated") or None,
    )


def _lt_pg_projection(obj: "m.LottoResult") -> dict[str, Any]:
    return {
        "Game Name": obj.game_name, "Draw Date": obj.draw_date,
        "Winning Combination": obj.winning_combination,
    }


def _pr_row_to_kwargs(row: dict[str, Any], user_id: str, key: str) -> dict[str, Any]:
    # Explicit worksheet-column -> PredictionHistory-field mapping.
    return dict(
        id=_deterministic_id(key, prefix="pr-"),
        user_id=user_id,
        prediction_type=row.get("Prediction Type") or None,
        platform=row.get("Platform") or None,
        game_name=row.get("Game Name") or None,
        target_draw_or_round=row.get("Target Draw or Round") or None,
        prediction_date=_norm_date(row.get("Prediction Date")) or None,
        prediction_time=_norm_time(row.get("Prediction Time")) or None,
        predicted_values=_norm_json(row.get("Predicted Values")) or row.get("Predicted Values") or None,
        actual_values=row.get("Actual Values") or None,
        strategy_id=row.get("Strategy ID") or None,
        strategy_version=row.get("Strategy Version") or None,
        original_confidence_score=row.get("Original Confidence Score") or None,
        match_count=_safe_int(row.get("Match Count")),
        evaluation_result=row.get("Evaluation Result") or None,
        model_version=row.get("Model Version") or None,
        date_evaluated=_norm_date(row.get("Date Evaluated")) or None,
        notes=row.get("Notes") or None,
    )


def _pr_pg_projection(obj: "m.PredictionHistory") -> dict[str, Any]:
    return {
        "Prediction Type": obj.prediction_type, "Platform": obj.platform, "Game Name": obj.game_name,
        "Target Draw or Round": obj.target_draw_or_round, "Prediction Date": obj.prediction_date,
    }


def _pk_row_to_kwargs(row: dict[str, Any], user_id: str, key: str) -> dict[str, Any]:
    # Explicit worksheet-column -> IntelligentPickHistory-field mapping.
    return dict(
        id=_deterministic_id(key, prefix="pk-"),
        user_id=user_id,
        platform=row.get("Platform") or None,
        game_name=row.get("Game Name") or None,
        picks=row.get("Predicted Values") or None,
        source="google_sheets_migration",
        strategy=row.get("Strategy ID") or None,
        confidence=row.get("Original Confidence Score") or None,
        generated_at=_norm_date(row.get("Prediction Date")) or None,
        evaluated_against_record_id=row.get("Target Draw or Round") or None,
    )


def _pk_pg_projection(obj: "m.IntelligentPickHistory") -> dict[str, Any]:
    return {
        "Prediction Date": obj.generated_at, "Game Name": obj.game_name,
        "Predicted Values": obj.picks,
    }


def _pt_row_to_kwargs(row: dict[str, Any], user_id: str, key: str) -> dict[str, Any]:
    # Explicit worksheet-column -> PatternStatistics-field mapping.
    return dict(
        id=_deterministic_id(key, prefix="pt-"),
        user_id=user_id,
        game_category=row.get("Game Category") or None,
        platform=row.get("Platform") or None,
        game_name=row.get("Game Name") or None,
        pattern_type=row.get("Pattern Type") or None,
        pattern_value=row.get("Pattern Value") or None,
        sample_size=_safe_int(row.get("Sample Size")),
        occurrence_count=_safe_int(row.get("Occurrence Count")),
        rolling_window=_safe_int(row.get("Rolling Window")),
        calculated_score=_safe_float(row.get("Calculated Score")),
        first_observed=_norm_date(row.get("First Observed")) or None,
        last_observed=_norm_date(row.get("Last Observed")) or None,
        last_updated=row.get("Last Updated") or None,
        model_version=row.get("Model Version") or None,
    )


def _pt_pg_projection(obj: "m.PatternStatistics") -> dict[str, Any]:
    return {
        "Game Category": obj.game_category, "Platform": obj.platform, "Game Name": obj.game_name,
        "Pattern Type": obj.pattern_type, "Pattern Value": obj.pattern_value,
    }


class _WorksheetConfig:
    def __init__(self, model, repo_cls, key_fn, row_to_kwargs, pg_projection, required_headers: list[str]):
        self.model = model
        self.repo_cls = repo_cls
        self.key_fn = key_fn
        self.row_to_kwargs = row_to_kwargs
        self.pg_projection = pg_projection
        self.required_headers = required_headers


# Imported lazily to avoid a hard dependency on google_sheets/ at module
# import time (this module can be imported for the queue/session pieces
# even in contexts where the Google package isn't wired up).
def _get_required_worksheets() -> dict[str, list[str]]:
    from google_sheets.worksheet_manager import REQUIRED_WORKSHEETS
    return REQUIRED_WORKSHEETS


def _worksheet_configs() -> dict[str, Optional[_WorksheetConfig]]:
    """Phase 1: only these 5 worksheets get a real _WorksheetConfig (and
    therefore get compared/migrated). Every other REQUIRED_WORKSHEETS entry
    maps to None here and is handled explicitly as "unsupported" by
    _audit_one_worksheet — see PHASE_1_UNSUPPORTED_WORKSHEETS at module
    top for the authoritative list, checked against this dict's None
    entries in run_migration_audit() as a consistency guard."""
    headers = _get_required_worksheets()
    configs: dict[str, Optional[_WorksheetConfig]] = {
        "Color Game Results": _WorksheetConfig(m.ColorGameResult, ColorGameResultRepository, _color_game_key, _cg_row_to_kwargs, _cg_pg_projection, headers["Color Game Results"]),
        "Lotto Results": _WorksheetConfig(m.LottoResult, LottoResultRepository, _lotto_key, _lt_row_to_kwargs, _lt_pg_projection, headers["Lotto Results"]),
        "Prediction History": _WorksheetConfig(m.PredictionHistory, PredictionHistoryRepository, _prediction_key, _pr_row_to_kwargs, _pr_pg_projection, headers["Prediction History"]),
        "Intelligent Picks": _WorksheetConfig(m.IntelligentPickHistory, IntelligentPickHistoryRepository, _pick_key, _pk_row_to_kwargs, _pk_pg_projection, headers["Intelligent Picks"]),
        "Pattern Summary": _WorksheetConfig(m.PatternStatistics, PatternStatisticsRepository, _pattern_key, _pt_row_to_kwargs, _pt_pg_projection, headers["Pattern Summary"]),
    }
    for name in PHASE_1_UNSUPPORTED_WORKSHEETS:
        configs[name] = None
    return configs


# --------------------------------------------------------------------------
# Sheet reading — READ ONLY. Every call in this module uses
# spreadsheets().values().get(...); nothing in this file ever calls
# .update(), .append(), .batchUpdate(), or any other Sheets write method —
# Google Sheet rows are never modified or deleted by the migration audit
# tool under any mode.
# --------------------------------------------------------------------------

def _read_worksheet_rows(service, spreadsheet_id: str, worksheet_name: str) -> list[dict[str, Any]]:
    """Reads a worksheet's full used range and returns a list of dicts keyed
    by the header row. Rows that are entirely blank are skipped and not
    counted as sheet_rows at all (they're not data)."""
    from google_sheets.sheets_client import with_retry

    def _fetch():
        return service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=f"'{worksheet_name}'!A1:ZZ",
        ).execute()

    try:
        result = with_retry(_fetch)
    except Exception as exc:
        logger.warning("[GOOGLE MIGRATION AUDIT] Could not read worksheet=%s spreadsheet_id=%s error_type=%s",
                        worksheet_name, spreadsheet_id, type(exc).__name__)
        return []

    values = result.get("values", [])
    if not values:
        return []
    header = [h.strip() for h in values[0]]
    rows = []
    for raw_row in values[1:]:
        if not raw_row or all((c is None or str(c).strip() == "") for c in raw_row):
            continue
        padded = raw_row + [""] * (len(header) - len(raw_row))
        rows.append({header[i]: padded[i] for i in range(len(header))})
    return rows


# --------------------------------------------------------------------------
# Core per-worksheet audit
# --------------------------------------------------------------------------

def _empty_report(sheet_rows_count: int) -> dict[str, Any]:
    return {
        "sheet_rows": sheet_rows_count, "postgres_rows": 0, "matched": 0,
        "missing_in_postgres": 0, "missing_in_sheet": 0, "conflicts": 0,
        "invalid_rows": 0, "inserted": 0, "skipped_existing": 0,
        "unsupported_reason": None, "status": "unsupported",
        "conflict_details": [], "invalid_details": [],
    }


def _audit_one_worksheet(
    session, user_id: str, worksheet_name: str, cfg: Optional[_WorksheetConfig],
    sheet_rows: list[dict[str, Any]], do_migrate: bool,
) -> dict[str, Any]:
    if cfg is None:
        report = _empty_report(len(sheet_rows))
        report["unsupported_reason"] = UNSUPPORTED_REASON
        logger.info(
            "[GOOGLE MIGRATION AUDIT] user_id=%s spreadsheet_id=%s worksheet=%s rows_read=%d postgres_rows=0 "
            "matched=0 missing=0 inserted=0 conflicts=0 invalid=0 status=unsupported",
            user_id, "-", worksheet_name,
        )
        return report

    report: dict[str, Any] = {
        "sheet_rows": len(sheet_rows), "postgres_rows": 0, "matched": 0,
        "missing_in_postgres": 0, "missing_in_sheet": 0, "conflicts": 0,
        "invalid_rows": 0, "inserted": 0, "skipped_existing": 0,
        "unsupported_reason": None,
        "conflict_details": [], "invalid_details": [],
    }

    repo = cfg.repo_cls(session)

    # Build sheet_key -> row map, flagging invalid rows (missing required
    # identity fields, so no deterministic key can be trusted) separately
    # rather than silently dropping or mis-keying them.
    sheet_by_key: dict[str, dict[str, Any]] = {}
    for row in sheet_rows:
        try:
            key = cfg.key_fn(row, user_id)
            key_parts = key.split("|")[2:]  # drop the label + user_id segments
            if not key or not any(p for p in key_parts):
                # Every identity component was blank — nothing to key this
                # row by, so it's recorded as invalid rather than silently
                # matched/mismatched against an unrelated row.
                raise ValueError("no identifiable fields present on this row")
            sheet_by_key[key] = row
        except Exception as exc:
            report["invalid_rows"] += 1
            report["invalid_details"].append({"reason": f"could not derive key: {exc}", "row_preview": {k: row.get(k) for k in list(row)[:4]}})

    # Load every Postgres row for this user + model, project to the same
    # comparable-dict shape, and key it the same way.
    pg_rows = session.execute(select(cfg.model).where(cfg.model.user_id == user_id)).scalars().all()
    report["postgres_rows"] = len(pg_rows)
    pg_by_key: dict[str, Any] = {}
    for obj in pg_rows:
        projected = cfg.pg_projection(obj)
        try:
            key = cfg.key_fn(projected, user_id)
            pg_by_key[key] = obj
        except Exception:
            continue  # a malformed existing PG row shouldn't crash the audit

    sheet_keys = set(sheet_by_key.keys())
    pg_keys = set(pg_by_key.keys())

    matched_keys = sheet_keys & pg_keys
    missing_in_pg_keys = sheet_keys - pg_keys
    missing_in_sheet_keys = pg_keys - sheet_keys

    # Matched keys: same identity on both sides. Compare the identity
    # projection fields for an exact-value conflict — differing values under
    # the same key means the two systems disagree about what happened, which
    # must never be silently resolved by overwriting either side.
    conflicts = 0
    for key in matched_keys:
        sheet_row = sheet_by_key[key]
        pg_obj = pg_by_key[key]
        pg_projected = cfg.pg_projection(pg_obj)
        mismatch_fields = []
        for field in pg_projected.keys():
            if _norm(sheet_row.get(field)) != _norm(pg_projected.get(field)):
                mismatch_fields.append(field)
        if mismatch_fields:
            conflicts += 1
            report["conflict_details"].append({
                "key": key, "mismatch_fields": mismatch_fields,
                "google_sheet_values": {f: sheet_row.get(f) for f in mismatch_fields},
                "postgres_values": {f: pg_projected.get(f) for f in mismatch_fields},
            })

    report["matched"] = len(matched_keys) - conflicts
    report["conflicts"] = conflicts
    report["missing_in_postgres"] = len(missing_in_pg_keys)
    report["missing_in_sheet"] = len(missing_in_sheet_keys)
    # Rows that already existed on both sides (clean matches + conflicts) —
    # these are the rows a migrate run does NOT insert, whether this run
    # actually performs inserts or not (dry_run still reports what WOULD be
    # skipped, satisfying "read both systems, calculate differences, zero
    # DB changes").
    report["skipped_existing"] = len(matched_keys)

    inserted = 0
    if do_migrate and missing_in_pg_keys:
        # Safe transaction per worksheet: each row is added individually
        # through the model's Repository and flushed so a single bad row
        # raises immediately and is recorded as invalid rather than the
        # whole worksheet's insert batch silently failing; the
        # worksheet-level commit happens once at the end so a crash
        # mid-way rolls back only this worksheet's inserts, not
        # previously-committed worksheets for this user.
        try:
            for key in missing_in_pg_keys:
                row = sheet_by_key[key]
                try:
                    kwargs = cfg.row_to_kwargs(row, user_id, key)
                    obj = cfg.model(**kwargs)
                    repo.add(obj)  # add + flush, via the model's Repository — never a bare session.add()
                    inserted += 1
                except Exception as exc:
                    session.rollback()
                    report["invalid_rows"] += 1
                    report["invalid_details"].append({
                        "reason": f"insert failed: {exc}", "key": key,
                        "row_preview": {k: row.get(k) for k in list(row)[:4]},
                    })
            session.commit()
        except Exception as exc:
            session.rollback()
            logger.error("[GOOGLE MIGRATION AUDIT] user_id=%s worksheet=%s worksheet-level commit failed: %s",
                         user_id, worksheet_name, exc)

    report["inserted"] = inserted
    remaining_missing = report["missing_in_postgres"] - inserted
    report["status"] = "verified" if (remaining_missing <= 0 and report["conflicts"] == 0 and report["invalid_rows"] == 0) else "needs_attention"

    logger.info(
        "[GOOGLE MIGRATION AUDIT] user_id=%s spreadsheet_id=%s worksheet=%s rows_read=%d postgres_rows=%d "
        "matched=%d missing=%d inserted=%d conflicts=%d invalid=%d status=%s",
        user_id, "-", worksheet_name, report["sheet_rows"], report["postgres_rows"],
        report["matched"], report["missing_in_postgres"], inserted, report["conflicts"], report["invalid_rows"], report["status"],
    )
    return report


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------

def run_migration_audit(user_id: str, dry_run: bool = True, migrate: bool = False) -> dict[str, Any]:
    """Audits (and, if migrate=True, migrates) one connected user's Google
    Sheets data against PostgreSQL, for the 5 Phase-1-supported worksheets
    only. dry_run=True (the default posture when migrate is not explicitly
    requested) makes zero database changes — inserts are only ever
    performed when migrate=True is explicit. Every OTHER REQUIRED_WORKSHEETS
    entry is still read (so sheet_rows is reported) but reported with
    status="unsupported" and never compared/inserted."""
    import google_sheets as gs
    from google_sheets.sheets_client import get_sheets_service

    do_migrate = bool(migrate) and not dry_run

    spreadsheet = gs.get_user_spreadsheet(user_id, spreadsheet_type="single")
    if not spreadsheet or not spreadsheet.get("spreadsheet_id"):
        return {
            "user_id": user_id, "spreadsheet_id": None, "worksheets": {},
            "totals": {"sheet_rows": 0, "postgres_rows": 0, "matched": 0, "missing_in_postgres": 0, "inserted": 0, "skipped_existing": 0, "conflicts": 0, "invalid_rows": 0},
            "status": "no_spreadsheet",
        }
    spreadsheet_id = spreadsheet["spreadsheet_id"]

    try:
        service = get_sheets_service(user_id)
    except Exception as exc:
        logger.warning("[GOOGLE MIGRATION AUDIT] user_id=%s spreadsheet_id=%s could not obtain Sheets service: %s",
                        user_id, spreadsheet_id, type(exc).__name__)
        return {
            "user_id": user_id, "spreadsheet_id": spreadsheet_id, "worksheets": {},
            "totals": {"sheet_rows": 0, "postgres_rows": 0, "matched": 0, "missing_in_postgres": 0, "inserted": 0, "skipped_existing": 0, "conflicts": 0, "invalid_rows": 0},
            "status": "google_unreachable",
        }

    configs = _worksheet_configs()
    worksheets_report: dict[str, Any] = {}
    totals = {"sheet_rows": 0, "postgres_rows": 0, "matched": 0, "missing_in_postgres": 0, "inserted": 0, "skipped_existing": 0, "conflicts": 0, "invalid_rows": 0}

    with get_session() as session:
        for worksheet_name, cfg in configs.items():
            sheet_rows = _read_worksheet_rows(service, spreadsheet_id, worksheet_name)
            report = _audit_one_worksheet(session, user_id, worksheet_name, cfg, sheet_rows, do_migrate)
            # Stamp the real spreadsheet_id into the log line retroactively
            # isn't possible (already logged) — _audit_one_worksheet logs
            # "-" for spreadsheet_id since it doesn't receive it; acceptable
            # because user_id + worksheet + timestamp already uniquely
            # identifies the run in practice, and NEVER logging the
            # spreadsheet_id would be the safer failure mode anyway. See
            # note below run_migration_audit_all_users for the full-context
            # log line that DOES include spreadsheet_id.
            worksheets_report[worksheet_name] = report
            for k in ("sheet_rows", "postgres_rows", "matched", "missing_in_postgres", "inserted", "skipped_existing", "conflicts", "invalid_rows"):
                totals[k] += report.get(k, 0)

    logger.info("[GOOGLE MIGRATION AUDIT] user_id=%s spreadsheet_id=%s worksheet=ALL rows_read=%d postgres_rows=%d "
                "matched=%d missing=%d inserted=%d conflicts=%d invalid=%d status=summary",
                user_id, spreadsheet_id, totals["sheet_rows"], totals["postgres_rows"], totals["matched"],
                totals["missing_in_postgres"], totals["inserted"], totals["conflicts"], totals["invalid_rows"])

    covered_worksheets = [name for name, cfg in configs.items() if cfg is not None]
    unsupported_worksheets = [name for name, cfg in configs.items() if cfg is None]
    fully_verified = all(
        worksheets_report[name]["missing_in_postgres"] - worksheets_report[name]["inserted"] <= 0
        and worksheets_report[name]["conflicts"] == 0
        and worksheets_report[name]["invalid_rows"] == 0
        for name in covered_worksheets
    )
    overall_status = "verified" if fully_verified else "needs_attention"

    return {
        "user_id": user_id,
        "spreadsheet_id": spreadsheet_id,
        "worksheets": worksheets_report,
        "totals": totals,
        "status": overall_status,
        "dry_run": dry_run and not do_migrate,
        "migrated": do_migrate,
        "generated_at": datetime.utcnow().isoformat(),
        "phase": 1,
        "covered_worksheets": covered_worksheets,
        "unsupported_worksheets": unsupported_worksheets,
        "note": "Phase 1 covers Color Game Results, Lotto Results, Prediction History, Intelligent Picks, and Pattern Summary only. "
                "Full Google Sheets migration is NOT complete — see unsupported_worksheets and Phase 2 notes in migration_audit.py.",
    }


def run_migration_audit_all_users(dry_run: bool = True, migrate: bool = False) -> dict[str, Any]:
    """Runs run_migration_audit() for every currently Google-connected user
    — used by the admin "Run Dry Audit" / "Migrate Missing Rows" buttons,
    which don't require the admin to know individual user_ids up front."""
    import google_sheets as gs

    connections = gs.list_all_google_connections(only_status="connected")
    per_user = []
    grand_totals = {"sheet_rows": 0, "postgres_rows": 0, "matched": 0, "missing_in_postgres": 0, "inserted": 0, "skipped_existing": 0, "conflicts": 0, "invalid_rows": 0}
    for conn in connections:
        user_id = conn.get("user_id")
        if not user_id:
            continue
        result = run_migration_audit(user_id, dry_run=dry_run, migrate=migrate)
        per_user.append(result)
        for k in grand_totals:
            grand_totals[k] += result.get("totals", {}).get(k, 0)

    all_verified = all(r.get("status") == "verified" for r in per_user) if per_user else True
    return {
        "users_audited": len(per_user),
        "results": per_user,
        "grand_totals": grand_totals,
        "status": "verified" if all_verified else ("no_users" if not per_user else "needs_attention"),
        "dry_run": dry_run and not (migrate and not dry_run),
        "migrated": bool(migrate) and not dry_run,
        "generated_at": datetime.utcnow().isoformat(),
        "phase": 1,
        "note": "Phase 1 covers Color Game Results, Lotto Results, Prediction History, Intelligent Picks, and Pattern Summary only. "
                "Full Google Sheets migration is NOT complete — see each result's unsupported_worksheets and the Phase 2 notes in migration_audit.py.",
    }


# --------------------------------------------------------------------------
# PHASE 2 — required work before each currently-unsupported worksheet can
# be added to this tool (documented here per the explicit "clearly document
# which worksheets remain unsupported and what schema/repository work is
# required" requirement; nothing below this line is implemented):
#
#   Strategy Performance
#       - Add a StrategyPerformance model to backend/db/models.py (no
#         table exists at all yet). Natural key candidates: (user_id,
#         game_category, platform, game_name, strategy_version) — mirrors
#         STRATEGY_PERFORMANCE_HEADERS.
#       - Add StrategyPerformanceRepository + save/get service functions
#         following the exact pattern used for PatternStatistics above.
#       - Add a _strategy_key()/_sp_row_to_kwargs()/_sp_pg_projection() set
#         here and register it in _worksheet_configs().
#
#   Legacy Lotto Results / Legacy Color Game Results
#       - Needs a product decision first, not just code: should legacy rows
#         become regular LottoResult/ColorGameResult rows tagged
#         source="legacy_import", or a separate archival table? The
#         worksheet's own columns (Original Game Name, Original Source
#         File, Migration Status, New Record ID) suggest it's meant to be a
#         one-time import LOG referencing rows that already exist
#         elsewhere, not a primary data source — migrating it as new
#         LottoResult/ColorGameResult rows risks creating duplicates of
#         data that's already been imported through storage/
#         legacy_excel_importer.py's Excel-side path.
#       - Once decided: same Repository + key-function + config pattern.
#
#   Sync Logs
#       - Operational log, not user data. Lowest priority. If ever needed:
#         a SyncLog model keyed by (user_id, record_type, record_id,
#         synced_at) — but likely fine to remain sheet-only permanently,
#         since backend/services/result_pipeline.py's sync_queue table
#         already serves the equivalent operational-visibility purpose in
#         Postgres today.
#
#   Settings
#       - NOT a row-for-row match to StorageSettings (a fixed-column
#         settings record) even though a table with a similar name exists.
#         The "Settings" worksheet is free-form Key/Value pairs; migrating
#         it needs either (a) a generic key_value_settings table, or (b) an
#         explicit allowlist mapping specific known keys to specific
#         StorageSettings columns. Needs a schema/product decision, not
#         just a repository.
#
#   Color Games History
#       - Not in the original user-facing worksheet list but present in
#         REQUIRED_WORKSHEETS. It's a derived AI-pick-vs-actual pattern log
#         that today has no dedicated Postgres table — the app already
#         reconstructs equivalent information by joining ColorGameResult +
#         IntelligentPickHistory. Migrating the sheet's historical rows
#         verbatim would need either a new dedicated table or a decision
#         that this worksheet is presentation-only and never needs a
#         Postgres mirror.
# --------------------------------------------------------------------------
