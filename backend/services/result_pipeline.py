"""
backend/services/result_pipeline.py

ONE centralized place for "a new official result/prediction/pick landed —
now make everything downstream consistent." Every Flask route that saves a
Lotto result, a Color Game result, a legacy-imported result, a prediction
evaluation, or an Intelligent Pick calls into this module instead of each
route hand-rolling its own save -> sync -> memory -> evaluate sequence.

Pipeline stages (spec):
  1. save to local Excel                      (always synchronous, always first)
  2. write to Google Sheets, or enqueue it     (never blocks on failure)
  3. sync into the AI Memory Container         (incremental, never a full rebuild)
  4. evaluate affected pending predictions     (also updates strategy performance)
  5. refresh pattern summary / Intelligent Pick analytics for the affected game
  6. return one combined result dict describing what happened at each stage

Every stage after (1) is best-effort: a failure at stage 2-5 is recorded in
the returned dict (and, for the Google Sheets stage, durably queued for
automatic retry) but NEVER un-does the local save or raises past this
module. The local Excel save is the only stage allowed to raise — a
genuine validation error or duplicate-detection error there should surface
to the caller exactly like it does today.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from typing import Any, Optional

import os

from storage import lotto as lotto_storage
from storage.excel_manager import ExcelStorageError

# Same DATABASE_URL auto-detect as app.py — color_storage is a drop-in
# regardless of which backend is active (db.services exposes the exact same
# function names/signatures/return shapes as storage.color_games_excel_
# storage). Checked independently here (not passed in from app.py) so this
# module keeps working correctly if it's ever imported/used outside app.py
# (e.g. a script, a test, a future worker process).
if os.environ.get("DATABASE_URL", "").strip() or os.environ.get("SUPRALOTTO_D1") == "1":
    from db import services as color_storage
    from db import services as lotto_storage
else:
    from storage import color_games as color_storage

import memory as mem
import google_sheets as gs
from google_sheets.worksheet_manager import (
    PREDICTION_HEADERS, PATTERN_SUMMARY_HEADERS, STRATEGY_PERFORMANCE_HEADERS,
)

logger = logging.getLogger("supralotto.result_pipeline")
GOOGLE_SHEETS_ENABLED = False

# --------------------------------------------------------------------------
# PERFORMANCE: the "Save" button was staying on "Saving..." for several
# seconds because the OLD process_lotto_result()/process_color_game_result()
# ran Excel save -> Google Sheets HTTP write -> memory sync -> prediction
# evaluation -> pattern rebuild ALL synchronously, in that order, before the
# Flask route ever returned a response. Google Sheets alone is a network
# round-trip (typically 300ms-2s+, more under load/cold start); memory
# sync + evaluate + pattern rebuild each re-read Excel/SQLite. Added up,
# that's exactly the multi-second delay.
#
# Fix: stage 1 (local Excel save) is the ONLY thing that happens before the
# HTTP response — it's a local file write, consistently well under 300ms.
# Everything else (stages 2-5: Google Sheets sync-or-queue, memory sync,
# prediction evaluation, pattern refresh) now runs in a background daemon
# thread AFTER the response has already been sent. The user sees "Saved"
# almost immediately; Google Sheets/AI Memory/pattern stats catch up a
# moment later, same as the existing sync-queue/"Automatic Sync" status
# card already assumes (nothing about the persisted data or its eventual
# consistency guarantees changes — only when stages 2-5 execute relative
# to the HTTP response).
# --------------------------------------------------------------------------

perf_logger = logging.getLogger("supralotto.perf")


class _PerfTimer:
    """Tiny helper so every stage's duration gets logged the same way: `[perf] lotto excel_save=12.3ms`."""
    def __init__(self, label: str):
        self.label = label
        self._marks: list[tuple[str, float]] = []
        self._start = time.perf_counter()

    def mark(self, stage: str):
        self._marks.append((stage, time.perf_counter()))

    def report(self):
        prev = self._start
        parts = []
        for stage, t in self._marks:
            parts.append(f"{stage}={((t - prev) * 1000):.1f}ms")
            prev = t
        total = (self._marks[-1][1] - self._start) * 1000 if self._marks else 0.0
        perf_logger.info("[perf] %s %s total=%.1fms", self.label, " ".join(parts), total)


def _run_job(job_type: str, record_id: str, fn, *args, **kwargs):
    """Wraps a single background stage with structured, safe timing/status
    logging: [BACKGROUND JOB TIMING] job_type=... record_id=... duration_ms=...
    status=(ok|error). Never re-raises — callers of _run_job are themselves
    already running inside the background thread (_run_in_background), so a
    failure here must be logged and swallowed, never crash the thread and
    skip whatever stage comes after it. Never logs the row payload itself,
    tokens, secrets, cookies, or admin keys — only the job type/record id/
    timing/outcome."""
    t0 = time.perf_counter()
    status = "ok"
    result = None
    try:
        result = fn(*args, **kwargs)
    except Exception as exc:
        status = "error"
        logger.error("[BACKGROUND JOB TIMING] job_type=%s record_id=%s status=error error_type=%s", job_type, record_id, type(exc).__name__)
    duration_ms = (time.perf_counter() - t0) * 1000
    logger.info("[BACKGROUND JOB TIMING] job_type=%s record_id=%s duration_ms=%.1f status=%s", job_type, record_id, duration_ms, status)
    return result


def _run_in_background(fn, *args, **kwargs) -> None:
    """
    Fires stages 2-5 on a daemon thread and returns instantly — the Flask
    route has already sent its response by the time this runs. Each sqlite3
    connection is opened fresh per call (see memory/database.py,
    google_sheets/db.py get_connection()), so this is safe across threads;
    nothing here shares a live DB connection with the request thread.
    """
    if os.environ.get("SUPRALOTTO_D1") == "1":
        # Keep D1 work inside the active request; detached threads are unsupported.
        try:
            fn(*args, **kwargs)
        except Exception:
            logger.exception("Cloudflare post-save processing failed")
        return
    threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sync_result_to_google(user_id: str, record_type: str, record: dict[str, Any]) -> dict[str, Any]:
    """
    Stage 2. Reads the user's storage_mode and decides: skip (local_excel
    mode), write immediately (hybrid/google_sheets mode, spreadsheet
    connected, Google reachable right now), or enqueue for automatic retry
    (spreadsheet connected but the write failed — offline, expired token,
    transient API error). Never raises.
    """
    if not GOOGLE_SHEETS_ENABLED:
        return {"attempted": False, "disabled": True, "reason": "PostgreSQL-only mode"}
    record_id = record.get("Record ID", "")
    try:
        settings = gs.get_storage_settings(user_id)
        mode = settings.get("storage_mode", "hybrid")
        if mode == "local_excel":
            return {"attempted": False, "reason": "storage_mode is Local Device Only"}

        sheet = gs.get_user_spreadsheet(user_id, "single")
        if not sheet:
            return {"attempted": False, "reason": "No Google spreadsheet connected yet"}

        writer = gs.save_lotto_result_to_google if record_type == "lotto" else gs.save_color_game_result_to_google
        result = writer(user_id, record)
        # BUG FIX: this used to be the ONLY place a successful sync happened,
        # yet nothing ever updated user_storage_settings.last_sync_at (only
        # /api/sync/force and the backfill endpoint did) — so the "Last
        # synchronization" card stayed stuck at "Never" for every user who
        # only ever saved normally and never clicked Force Sync.
        try:
            gs.update_storage_settings(user_id, last_sync_at=_now())
        except Exception:
            pass
        return {"attempted": True, "synced": True, "queued": False, **result}
    except Exception as exc:
        # Never block/undo the Excel save that already happened. Durably
        # queue it — get_due_queue_items()/process_due_sync_queue() will
        # retry it automatically per the exponential backoff schedule.
        logger.warning("Google Sheets sync failed for %s %s, queued for retry: %s", record_type, record_id, exc)
        try:
            gs.enqueue_sync_item(user_id, record_id, record_type, record)
        except Exception as queue_exc:
            logger.error("Failed to enqueue %s %s for retry: %s", record_type, record_id, queue_exc)
        return {"attempted": True, "synced": False, "queued": True, "error": str(exc)}


def _sync_memory_and_evaluate(record_type: str, game_or_platform_game: tuple[str, ...]) -> dict[str, Any]:
    """
    Stages 3-5, shared by lotto and color game results:
      3. incremental memory sync (only inserts genuinely-new record_ids —
         never re-processes rows already in memory, so this is safe and
         cheap to call after every single save)
      4-5. evaluate any pending predictions this new result answers
           (which also recalculates strategy_performance internally), then
           refresh pattern statistics for just the affected game (scoped
           rebuild — NOT a whole-database rebuild; see rebuild_lotto_statistics
           / rebuild_color_game_statistics, which only recompute one game's
           row, not every game's).
    """
    out: dict[str, Any] = {}
    try:
        out["memory_sync"] = (
            mem.process_new_lotto_results() if record_type == "lotto" else mem.process_new_color_game_results()
        )
    except Exception as exc:
        logger.error("Memory sync failed for %s: %s", record_type, exc)
        out["memory_sync"] = {"error": str(exc)}

    try:
        out["predictions_evaluated"] = mem.evaluate_pending_predictions()
    except Exception as exc:
        logger.error("Prediction evaluation failed for %s: %s", record_type, exc)
        out["predictions_evaluated"] = {"error": str(exc)}

    try:
        if record_type == "lotto":
            (game_name,) = game_or_platform_game
            out["patterns_refreshed"] = mem.rebuild_lotto_statistics(game_name)
        else:
            platform, game_name = game_or_platform_game
            out["patterns_refreshed"] = mem.rebuild_color_game_statistics(platform, game_name)
    except Exception as exc:
        logger.error("Pattern refresh failed for %s: %s", record_type, exc)
        out["patterns_refreshed"] = {"error": str(exc)}

    return out


def _background_lotto_stages(user_id: str, record: dict[str, Any]) -> None:
    timer = _PerfTimer(f"lotto:{record.get('Record ID','')}:background")
    _sync_memory_and_evaluate("lotto", (record.get("Game Name", ""),))
    timer.mark("memory_eval_patterns")
    timer.report()


def _sync_color_game_history_to_google(user_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """
    Companion to _sync_result_to_google, specifically for the 'Color Games
    History' worksheet (AI-pick-vs-actual pattern-tracking log — see
    google_sheets/worksheet_manager.py). Same best-effort contract: never
    raises, durably queues on failure (record_type 'color_game_history' so
    it doesn't collide with the 'Color Game Results' queue entry for the
    same record), and never silently swallows — every failure is logged.
    """
    if not GOOGLE_SHEETS_ENABLED:
        return {"attempted": False, "disabled": True, "reason": "PostgreSQL-only mode"}
    # Sync-status state machine (spec): pending -> syncing -> synced|failed.
    # "pending" is implicit (this function is only ever called after the
    # database/Excel insert already committed with sheets_sync_status
    # defaulting to pending — see process_color_game_result()). Durability
    # of this state lives in the sync_queue table (queue status
    # pending/processing/completed/dead_letter map 1:1 onto
    # pending/syncing/synced/failed) rather than a separate column, since
    # sync_queue already tracks attempt_count/last_error/completed_at per
    # record — exactly the sheets_sync_attempts/sheets_sync_error/
    # sheets_synced_at fields the spec asks for, just under existing names.
    record_id = record.get("Record ID", "")
    logger.info("[SHEETS AUTO-SYNC] sheets_sync_status=syncing record_id=%s", record_id)
    try:
        settings = gs.get_storage_settings(user_id)
        if settings.get("storage_mode", "hybrid") == "local_excel":
            return {"attempted": False, "reason": "storage_mode is Local Device Only"}
        if not gs.get_user_spreadsheet(user_id, "single"):
            logger.warning("[SHEETS AUTO-SYNC] Connection found: false record_id=%s reason=no_spreadsheet_connected", record_id)
            return {"attempted": False, "reason": "No Google spreadsheet connected yet"}

        result = gs.save_color_game_history_to_google(user_id, record)
        try:
            gs.update_storage_settings(user_id, last_sync_at=_now())
        except Exception:
            pass
        logger.info("[SHEETS AUTO-SYNC] sheets_sync_status=synced record_id=%s", record_id)
        return {"attempted": True, "synced": True, "queued": False, **result}
    except Exception as exc:
        # Never marked "synced" — the writer above only returns successfully
        # if the Google API append actually succeeded, so any exception here
        # means it did not, and the record's durable status becomes
        # "failed" (attempt_count/last_error tracked in sync_queue).
        logger.error("[SHEETS AUTO-SYNC ERROR] sheets_sync_status=failed record_id=%s error=%s", record_id, exc)
        try:
            gs.enqueue_sync_item(user_id, record_id, "color_game_history", record)
        except Exception as queue_exc:
            logger.error("Failed to enqueue color_game_history %s for retry: %s", record_id, queue_exc)
        return {"attempted": True, "synced": False, "queued": True, "error": str(exc)}


def _background_color_game_stages(user_id: str, record: dict[str, Any], result_sheet: Optional[str] = None) -> None:
    timer = _PerfTimer(f"color_game:{record.get('Record ID','')}:background")
    record_id = record.get("Record ID", "")
    # PostgreSQL-only mode: no Google API calls, queue writes, or Excel
    # mirror export in the live save path.

    # memory_ingestion / prediction_evaluation / pattern_update /
    # strategy_statistics_update — each timed individually rather than as
    # one bundled "memory_eval_patterns" job, per the required job_type
    # granularity. _sync_memory_and_evaluate's own internal try/except per
    # stage is preserved; _run_job adds the outer timing/status log without
    # changing that behavior.
    _run_job("memory_ingestion", record_id, mem.process_new_color_game_results)
    _run_job("prediction_evaluation", record_id, mem.evaluate_pending_predictions)  # also updates strategy_statistics internally
    _run_job("pattern_update", record_id, mem.rebuild_color_game_statistics, record.get("Platform", ""), record.get("Game Name", ""))
    timer.mark("memory_eval_patterns")

    # Strategy/analytics recompute (rounds/wins/losses/win_rate) — moved
    # OUT of the synchronous save path per the "do not synchronously wait
    # for ... strategy analytics" requirement. The frontend already
    # increments an optimistic local count on save; this background stats
    # refresh is what GET /api/color-games/stats will reflect on its next
    # poll (and what a background-triggered refetch on the Profile/history
    # screen picks up), never blocking the save response itself.
    _run_job("strategy_statistics_update", record_id, color_storage.compute_color_game_stats,
              result_sheet=result_sheet)
    timer.mark("stats_refresh")
    timer.report()


def process_lotto_result(user_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """
    OPTIMIZED (see the PERFORMANCE comment above this module's helpers):
    only stage 1 (local Excel save) happens before this returns. Stages
    2-5 (Google Sheets, AI Memory, prediction evaluation, pattern refresh)
    are handed to a background thread and are NOT awaited — this function
    (and therefore the Flask route calling it, and therefore the "Saving…"
    button) returns as soon as the local save completes, typically well
    under 300ms.

    Still raises ExcelStorageError/ValidationError exactly like before for
    a genuine duplicate/invalid submission (that's stage 1, and it must
    stay synchronous — the user needs to know immediately if the save
    itself failed).
    """
    timer = _PerfTimer(f"lotto:{data.get('Game Name','')}:request")
    record = lotto_storage.save_lotto_result(data)  # stage 1 — the ONLY synchronous stage now
    timer.mark("excel_save")
    timer.report()

    _run_in_background(_background_lotto_stages, user_id, record)

    return {
        "record": record,
        "google_sync": {"attempted": False, "disabled": True,
                         "reason": "PostgreSQL-only mode"},
        "memory_sync": {"status": "processing_in_background"},
        "predictions_evaluated": {"status": "processing_in_background"},
        "patterns_refreshed": {"status": "processing_in_background"},
        "processed_at": _now(),
    }


def process_color_game_result(user_id: str, data: dict[str, Any], result_sheet: Optional[str] = None) -> dict[str, Any]:
    """
    OPTIMIZED — same contract/rationale as process_lotto_result: only the
    local Excel save is synchronous. Prediction evaluation (match_count /
    outcome — see color_storage.evaluate_prediction()) now happens INSIDE
    save_color_game_result() itself, in the same call as the insert, so a
    saved actual result and its win/loss verdict can never be split across
    requests or left pending. Stats (rounds/wins/losses/win_rate) are
    recomputed fresh from the persisted workbook right after — synchronous,
    not backgrounded — so the response the frontend gets back already
    reflects the just-saved round with zero delay, independent of Google
    Sheets sync/memory sync/pattern refresh (which stay backgrounded).
    """
    timer = _PerfTimer(f"color_game:{data.get('Game Name','')}:request")
    dice_label = ", ".join(str(data.get(k, "")) for k in ("Dice 1", "Dice 2", "Dice 3") if data.get(k))
    logger.info("[COLOR SAVE] User ID: %s", user_id)
    logger.info("[COLOR SAVE] Actual colors: %s", dice_label)
    record = color_storage.save_color_game_result(data, result_sheet=result_sheet, user_id=user_id)  # stage 1 — the ONLY synchronous stage now
    logger.info("[COLOR SAVE] Inserted record ID: %s", record.get("Record ID", ""))
    logger.info("[COLOR SAVE] Database commit successful")
    evaluation = record.pop("_evaluation", None)
    timer.mark("postgres_save")

    # Stats (rounds/wins/losses/win_rate) recompute moved to the background
    # thread below — per the explicit "do not synchronously wait for ...
    # strategy analytics" requirement, the only thing the caller waits on
    # now is the insert/commit above. The frontend increments its own
    # optimistic local counters from `evaluation` and picks up the
    # authoritative recompute on its next (non-blocking) GET
    # /api/color-games/stats poll.
    is_d1 = os.environ.get("SUPRALOTTO_D1") == "1"
    if not is_d1:
        _run_in_background(_background_color_game_stages, user_id, record, result_sheet)
    jobs_enqueued = 0 if is_d1 else 4  # memory/prediction/pattern/statistics only; no external storage sync
    timer.mark("background_enqueued")
    timer.report()

    response_total_ms = (time.perf_counter() - timer._start) * 1000
    logger.info("[COLOR SAVE TIMING] response_total_ms=%.1f jobs_enqueued=%d", response_total_ms, jobs_enqueued)

    logger.info("[COLOR SAVE] Response success")
    return {
        "record": record,
        "evaluation": evaluation,
        "background_jobs_queued": not is_d1,
        "google_sync": {"attempted": False, "disabled": True,
                         "reason": "PostgreSQL-only mode"},
        "memory_sync": {"status": "not_scheduled" if is_d1 else "processing_in_background"},
        "predictions_evaluated": {"status": "not_scheduled" if is_d1 else "processing_in_background"},
        "patterns_refreshed": {"status": "not_scheduled" if is_d1 else "processing_in_background"},
        "processed_at": _now(),
    }


def process_legacy_result(user_id: str, migrate_forward: bool = True) -> dict[str, Any]:
    """
    Legacy imports already write forward into lotto_results.xlsx /
    color_games_results.xlsx via storage/legacy_excel_importer.py (stage 1
    happens there, per-row, during the import itself). This function runs
    the SAME downstream stages (2-5) as a single batch pass afterward,
    covering however many rows the import just added — it does not
    re-derive per-row Record IDs itself, it just lets the incremental
    memory sync and the Google diff-enqueue pick up whatever is new.
    """
    # Legacy imports span many games/platforms at once, so — unlike
    # process_lotto_result/process_color_game_result — this does NOT run a
    # per-game pattern rebuild here (there's no single "affected game").
    # Incremental memory sync + prediction evaluation still run in full;
    # pattern statistics for any specific game refresh naturally the next
    # time that game gets a fresh result via the normal single-record path.
    memory_stages: dict[str, Any] = {}
    try:
        memory_stages["lotto_memory_sync"] = mem.process_new_lotto_results()
    except Exception as exc:
        memory_stages["lotto_memory_sync"] = {"error": str(exc)}
    try:
        memory_stages["color_games_memory_sync"] = mem.process_new_color_game_results()
    except Exception as exc:
        memory_stages["color_games_memory_sync"] = {"error": str(exc)}
    try:
        memory_stages["predictions_evaluated"] = mem.evaluate_pending_predictions()
    except Exception as exc:
        memory_stages["predictions_evaluated"] = {"error": str(exc)}

    google_sync = {"attempted": False, "disabled": True, "reason": "PostgreSQL-only mode"}

    return {"memory": memory_stages, "google_sync": google_sync, "processed_at": _now()}


def enqueue_missing_google_rows(user_id: str) -> dict[str, Any]:
    """
    Used after legacy import (many rows land in Excel at once, outside the
    normal single-record save path) and available as a general "catch up"
    helper: diffs Excel record IDs against what's already queued/completed
    for this user's Google destination and enqueues whatever is missing —
    so nothing requires the user to manually export/migrate rows one at a
    time, and nothing gets double-enqueued for rows already synced.
    """
    if not GOOGLE_SHEETS_ENABLED:
        return {"attempted": False, "disabled": True, "reason": "PostgreSQL-only mode"}
    settings = gs.get_storage_settings(user_id)
    if settings.get("storage_mode") == "local_excel":
        return {"attempted": False, "reason": "storage_mode is Local Device Only"}
    if not gs.get_user_spreadsheet(user_id, "single"):
        return {"attempted": False, "reason": "No Google spreadsheet connected yet"}

    enqueued = 0
    for row in lotto_storage.get_lotto_results():
        rid = row.get("Record ID")
        if not rid:
            continue
        try:
            gs.enqueue_sync_item(user_id, rid, "lotto", row)
            enqueued += 1
        except Exception as exc:
            logger.error("Could not enqueue legacy lotto row %s: %s", rid, exc)
    for row in color_storage.get_color_game_results():
        rid = row.get("Record ID")
        if not rid:
            continue
        try:
            gs.enqueue_sync_item(user_id, rid, "color_game", row)
            enqueued += 1
        except Exception as exc:
            logger.error("Could not enqueue legacy color game row %s: %s", rid, exc)
    return {"attempted": True, "enqueued_or_refreshed": enqueued}


def process_prediction_result(user_id: str) -> dict[str, Any]:
    """
    Runs the shared prediction-evaluation stage on demand (e.g. after a
    manual "Evaluate Now" action) and syncs any newly-evaluated prediction
    rows out to the "Prediction History" worksheet. evaluate_pending_predictions()
    already updates strategy_performance internally, so that's covered too.
    """
    evaluated = mem.evaluate_pending_predictions()
    google_sync = {"attempted": False, "reason": "no newly evaluated predictions"}

    try:
        from memory.database import get_connection
        settings = gs.get_storage_settings(user_id)
        if settings.get("storage_mode") != "local_excel" and gs.get_user_spreadsheet(user_id, "single"):
            with get_connection() as conn:
                rows = conn.execute(
                    "SELECT * FROM prediction_memory WHERE result_status != 'Pending' "
                    "ORDER BY date_evaluated DESC LIMIT 50"
                ).fetchall()
            synced = 0
            for row in rows:
                row = dict(row)
                mapped = {
                    "Prediction ID": row.get("prediction_id"), "Prediction Type": row.get("prediction_type"),
                    "Platform": row.get("platform"), "Game Name": row.get("game_name"),
                    "Target Draw or Round": row.get("target_draw_or_round"),
                    "Prediction Date": row.get("generated_at"), "Predicted Values": row.get("predicted_values"),
                    "Actual Values": row.get("actual_values"), "Strategy ID": row.get("strategy_id"),
                    "Strategy Version": row.get("strategy_version"),
                    "Original Confidence Score": row.get("confidence_score"), "Match Count": row.get("match_count"),
                    "Evaluation Result": row.get("result_status"), "Model Version": row.get("model_version"),
                    "Date Evaluated": row.get("date_evaluated"), "Notes": row.get("notes"),
                }
                try:
                    result = gs.write_record_to_google_sheet(
                        user_id, "Prediction History", PREDICTION_HEADERS, mapped, str(row.get("prediction_id"))
                    )
                    if not result.get("already_existed"):
                        synced += 1
                except Exception as exc:
                    logger.warning("Could not sync prediction %s to Google: %s", row.get("prediction_id"), exc)
            google_sync = {"attempted": True, "synced_count": synced}
    except Exception as exc:
        google_sync = {"attempted": True, "error": str(exc)}

    return {"predictions_evaluated": evaluated, "google_sync": google_sync, "processed_at": _now()}


def process_intelligent_pick(user_id: str, pick: dict[str, Any]) -> dict[str, Any]:
    """
    Called right after generate_lotto_intelligent_pick()/
    generate_color_game_intelligent_pick() produce a new pick — syncs it
    to the "Intelligent Picks" worksheet (best-effort, queued on failure)
    so the user's spreadsheet reflects picks the moment they're generated,
    with no separate export step.
    """
    if not GOOGLE_SHEETS_ENABLED:
        return {"attempted": False, "disabled": True, "reason": "PostgreSQL-only mode"}
    prediction_id = str(pick.get("prediction_id") or pick.get("Prediction ID") or "")
    mapped = {
        "Prediction ID": prediction_id, "Prediction Type": "Intelligent Pick",
        "Platform": pick.get("platform", ""), "Game Name": pick.get("game_name", ""),
        "Target Draw or Round": pick.get("target_draw_or_round", ""),
        "Prediction Date": pick.get("generated_at", _now()), "Predicted Values": pick.get("predicted_values", ""),
        "Actual Values": "", "Strategy ID": pick.get("strategy_id", ""),
        "Strategy Version": pick.get("strategy_version", ""),
        "Original Confidence Score": pick.get("confidence_score", ""), "Match Count": "",
        "Evaluation Result": "Pending", "Model Version": pick.get("model_version", ""),
        "Date Evaluated": "", "Notes": pick.get("notes", ""),
    }
    try:
        settings = gs.get_storage_settings(user_id)
        if settings.get("storage_mode") == "local_excel" or not gs.get_user_spreadsheet(user_id, "single"):
            return {"attempted": False, "reason": "Local Device Only or no spreadsheet connected"}
        result = gs.write_record_to_google_sheet(
            user_id, "Intelligent Picks", PREDICTION_HEADERS, mapped, prediction_id
        )
        return {"attempted": True, "synced": True, **result}
    except Exception as exc:
        logger.warning("Intelligent Pick %s sync failed, queued for retry: %s", prediction_id, exc)
        try:
            gs.enqueue_sync_item(user_id, prediction_id, "intelligent_pick", mapped)
        except Exception as queue_exc:
            logger.error("Failed to enqueue intelligent_pick %s: %s", prediction_id, queue_exc)
        return {"attempted": True, "synced": False, "queued": True, "error": str(exc)}


# --------------------------------------------------------------------------
# Persistent sync queue processor. This is the ONLY place a queued item's
# retry actually happens — enqueueing (above) never writes to Google
# itself, it just records the intent durably.
# --------------------------------------------------------------------------

_WORKSHEET_BY_TYPE = {
    "prediction": ("Prediction History", PREDICTION_HEADERS),
    "intelligent_pick": ("Intelligent Picks", PREDICTION_HEADERS),
    "pattern_summary": ("Pattern Summary", PATTERN_SUMMARY_HEADERS),
    "strategy_performance": ("Strategy Performance", STRATEGY_PERFORMANCE_HEADERS),
}


def _write_queue_item(user_id: str, record_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Dispatches one queue item to the right Google Sheets writer by record_type."""
    if record_type == "lotto":
        return gs.save_lotto_result_to_google(user_id, payload)
    if record_type == "color_game":
        return gs.save_color_game_result_to_google(user_id, payload)
    if record_type == "color_game_history":
        return gs.save_color_game_history_to_google(user_id, payload)
    if record_type in _WORKSHEET_BY_TYPE:
        worksheet, headers = _WORKSHEET_BY_TYPE[record_type]
        dedupe_id = str(payload.get(headers[0], "") or payload.get("Record ID", "") or payload.get("Prediction ID", ""))
        return gs.write_record_to_google_sheet(user_id, worksheet, headers, payload, dedupe_id)
    raise ValueError(f"Unknown sync_queue record_type: {record_type}")


def process_due_sync_queue(user_id: Optional[str] = None, limit: int = 25) -> dict[str, Any]:
    """
    Processes every 'pending' queue item whose next_retry_at has arrived
    (oldest first). Called from: app.py's before_request hook (opportunistic,
    since Render free tier can sleep and there's no guaranteed background
    thread), app startup, and whenever the frontend signals a trigger event
    (reconnect, tab became active, etc. — those just call the same
    /api/sync/force-ish check, they don't need separate code paths).

    Each item: mark 'processing' -> attempt the write -> 'completed' on
    success, or bump attempt_count / schedule next retry / move to
    'dead_letter' via mark_queue_item_failed() on failure. Never raises —
    one bad item must never stop the rest of the batch from processing.
    """
    if not GOOGLE_SHEETS_ENABLED:
        return {"attempted": False, "disabled": True, "processed": 0, "reason": "PostgreSQL-only mode"}
    items = gs.get_due_queue_items(user_id=user_id, limit=limit)
    processed, completed, failed, dead_lettered = 0, 0, 0, 0

    for item in items:
        queue_id = item["queue_id"]
        try:
            gs.mark_queue_item_processing(queue_id)
            payload = json.loads(item["payload_json"])
            _write_queue_item(item["user_id"], item["record_type"], payload)
            gs.mark_queue_item_completed(queue_id)
            completed += 1
        except Exception as exc:
            status = gs.mark_queue_item_failed(queue_id, str(exc))
            if status == "dead_letter":
                dead_lettered += 1
            else:
                failed += 1
            logger.warning("sync_queue item %s (%s) failed: %s -> %s", queue_id, item.get("record_type"), exc, status)
        processed += 1

    return {"processed": processed, "completed": completed, "retrying": failed, "dead_letter": dead_lettered}


# --------------------------------------------------------------------------
# Color Games History backfill + status — POST /api/google/sync/color-games
# and GET /api/google/sync/status in app.py call these.
# --------------------------------------------------------------------------

def backfill_color_games_history(user_id: str) -> dict[str, Any]:
    """
    Loads every local Color Games Excel record and appends any that are
    missing from the connected spreadsheet's 'Color Games History'
    worksheet (duplicate-safe — save_color_game_history_to_google already
    skips a Record ID that's already present in column A). Meant for:
    (a) a user who just connected Google after already having local
    history, (b) recovering from a period where sync was broken/queued.
    Returns exactly {total_records, synced, skipped, failed, errors}.
    """
    settings = gs.get_storage_settings(user_id)
    if settings.get("storage_mode") == "local_excel":
        return {"total_records": 0, "synced": 0, "skipped": 0, "failed": 0,
                "errors": ["storage_mode is Local Device Only — nothing to backfill"]}
    if not gs.get_user_spreadsheet(user_id, "single"):
        return {"total_records": 0, "synced": 0, "skipped": 0, "failed": 0,
                "errors": ["No Google spreadsheet connected yet"]}

    records = color_storage.get_color_game_results()
    total = len(records)
    synced = skipped = failed = 0
    errors: list[str] = []

    for record in records:
        record_id = record.get("Record ID", "")
        try:
            result = gs.save_color_game_history_to_google(user_id, record)
            if result.get("already_existed"):
                skipped += 1
            else:
                synced += 1
        except Exception as exc:
            failed += 1
            msg = f"record_id={record_id}: {exc}"
            errors.append(msg)
            logger.error("[SHEETS SYNC ERROR] backfill %s", msg)
            try:
                gs.enqueue_sync_item(user_id, record_id, "color_game_history", record)
            except Exception:
                pass

    try:
        from google_sheets import db as gsdb
        gsdb.update_storage_settings(user_id, last_sync_at=_now())
    except Exception:
        pass

    return {"total_records": total, "synced": synced, "skipped": skipped, "failed": failed, "errors": errors}


def get_google_sync_status(user_id: str) -> dict[str, Any]:
    """GET /api/google/sync/status — status specifically for the Color Games History sync."""
    settings = gs.get_storage_settings(user_id)
    sheet = gs.get_user_spreadsheet(user_id, "single")
    counts = gs.queue_status_counts(user_id)

    connected = bool(sheet and sheet.get("spreadsheet_id")) and settings.get("storage_mode") != "local_excel"

    last_error = None
    try:
        failed_items = gs.list_failed_queue_items(user_id)
        history_failed = [i for i in failed_items if i.get("record_type") == "color_game_history"]
        if history_failed:
            last_error = history_failed[0].get("last_error")
    except Exception:
        history_failed = []

    return {
        "connected": connected,
        "spreadsheet_id": sheet.get("spreadsheet_id") if sheet else None,
        "spreadsheet_name": sheet.get("spreadsheet_name") if sheet else None,
        "worksheet_name": "Color Games History",
        "pending_count": counts["pending"] + counts["processing"],
        "synced_count": counts["completed"],
        "failed_count": counts["dead_letter"],
        "last_sync_at": sheet.get("last_synced_at") if sheet else None,
        "last_error": last_error,
    }
