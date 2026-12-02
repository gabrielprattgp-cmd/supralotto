"""
app.py

SupraLotto REST API backend — a standalone Flask service. This is a pure
JSON API; it serves NO HTML, NO frontend assets, and is never deployed to
Cloudflare/Pages/Workers. It is meant to run on a normal Python host
(Render, Railway, or a local machine) and be called over HTTPS by the
separately-deployed static frontend (Cloudflare Pages).

Architecture:
    frontend/  (HTML/CSS/JS, static) -> Cloudflare Pages
    backend/   (this Flask app)      -> Render / Railway / local
    Communication: REST API only, over CORS with an explicit origin
    allowlist (ALLOWED_ORIGINS env var) — never "*", since cookies are used.

Every write ultimately goes through the storage/ package (openpyxl),
memory/ (SQLite), and google_sheets/ (per-user OAuth) — none of that
changed in this refactor. Only how the app is served/reached changed.

Run locally:
    pip install -r requirements.txt
    python app.py
Then point the frontend's config.js at http://127.0.0.1:5000.
See DEPLOYMENT.md for the split Cloudflare Pages + Render/Railway setup.
"""

from __future__ import annotations

import os
import hmac
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()  # reads .env for GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET / GOOGLE_REDIRECT_URI / ALLOWED_ORIGINS / FRONTEND_URL

# Without this, Python's root logger defaults to WARNING and every
# logger.info(...) call in this codebase — including the [perf] save-flow
# timing logs added for the Save-button speed fix — silently never prints
# anywhere, on Render or locally. INFO-and-up to stdout, so Render's log
# viewer (and `python app.py`'s own console) both show it.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

from flask import Flask, jsonify, request, redirect, send_file, session
from flask_cors import CORS
from werkzeug.utils import secure_filename

from storage import (
    initialize_excel_storage,
    validate_excel_files,
    lotto,
    color_games as color_games_excel,
    legacy,
    backups,
)
from storage.excel_manager import ExcelStorageError, ExcelFileLockedError, ValidationError, STORAGE_DIR, logger

import memory as mem
import google_sheets as gs
from services import result_pipeline
from services.color_ranking import rank_color_combinations

POSTGRES_ONLY_MODE = True
_COLOR_MASTER_LOCK = threading.Lock()
_COLOR_MASTER_RUNS: dict[tuple[str, str], dict[str, object]] = {}


def _schedule_daily_color_master(user_id: str, platform: str, game_name: str, rounds: int) -> dict[str, object]:
    """Run the Color Games mastery refresh once per UTC day per user/game.

    The Smart Picker still calculates from all PostgreSQL rows synchronously;
    this nightly-style refresh updates the AI memory/pattern aggregates in the
    background so the next day's picks start with a fully refreshed model.
    """
    if os.environ.get("SUPRALOTTO_D1") == "1":
        # Workers cannot spawn detached Python threads. Smart Pick already
        # computes its recommendations from persisted history below.
        return {"status": "not_applicable", "reason": "background_threads_unsupported"}
    day = datetime.now(timezone.utc).date().isoformat()
    key = (user_id, game_name)
    with _COLOR_MASTER_LOCK:
        state = _COLOR_MASTER_RUNS.get(key)
        if state and state.get("day") == day:
            # Keep the UI truthfully completed after the background pass has
            # finished. Returning a new status such as ``already_mastered``
            # made the frontend fall back to the generic "scheduled" label
            # on every subsequent Smart Pick request.
            if state.get("status") == "mastered":
                return {**state, "status": "mastered"}
            if state.get("status") == "failed":
                return {**state, "status": "failed"}
            return {**state, "status": "mastering"}
        state = {"day": day, "status": "mastering", "rounds": rounds, "started_at": datetime.now(timezone.utc).isoformat()}
        _COLOR_MASTER_RUNS[key] = state

    def run():
        try:
            mem.process_new_color_game_results()
            mem.evaluate_pending_predictions()
            mem.rebuild_color_game_statistics(platform, game_name)
            with _COLOR_MASTER_LOCK:
                _COLOR_MASTER_RUNS[key] = {**state, "status": "mastered", "completed_at": datetime.now(timezone.utc).isoformat()}
            logger.info("[COLOR MASTER] daily mastery complete user=%s game=%s rounds=%s", user_id, game_name, rounds)
        except Exception as exc:
            with _COLOR_MASTER_LOCK:
                _COLOR_MASTER_RUNS[key] = {**state, "status": "failed", "error": type(exc).__name__}
            logger.error("[COLOR MASTER] daily mastery failed user=%s game=%s error=%s", user_id, game_name, type(exc).__name__)

    threading.Thread(target=run, name="color-games-daily-master", daemon=True).start()
    return state

# --------------------------------------------------------------------------
# Neon PostgreSQL migration — auto-detect per spec: DATABASE_URL present
# means Postgres (Neon) is the source of truth via backend/db/ (SQLAlchemy);
# DATABASE_URL absent keeps the original openpyxl Excel storage exactly as
# before (zero behavior change for anyone not yet on the DB). Color Games is
# the fully-wired reference cutover — db.services exposes the EXACT same
# function names/signatures/return shapes as storage/color_games_excel_
# storage.py, so `color_games` below is a drop-in regardless of which one
# gets bound. Excel becomes export-only when the DB is active (see
# db/excel_export.py, called from services/result_pipeline.py).
# --------------------------------------------------------------------------
USE_D1 = os.environ.get("SUPRALOTTO_D1", "").strip() == "1"
USE_DATABASE = bool(os.environ.get("DATABASE_URL", "").strip()) or USE_D1
if USE_DATABASE:
    from db import services as color_games
    from db.base import Base as _db_base
    from db.session import get_engine as _db_get_engine, DATABASE_BACKEND as _db_backend
    from db import models as _db_models  # noqa: F401 — import registers all tables on Base.metadata
    logger.info("[DATABASE] DATABASE_URL is set — using Postgres/SQLAlchemy backend (%s) as source of truth.", _db_backend)
    logger.info("[DATABASE] Excel is now export-only. Google integration (OAuth, spreadsheets, sync queue, "
                "storage settings) now lives ONLY in Postgres — google_sheets/db.py no longer touches SQLite "
                "when DATABASE_URL is set.")
    if not USE_D1:
        _db_base.metadata.create_all(_db_get_engine())  # local/Postgres convenience; D1 uses checked-in migrations
    logger.info("[DATABASE] PostgreSQL-only fast startup — legacy Excel/Google migrations skipped.")
else:
    color_games = color_games_excel
    logger.info("[DATABASE] DATABASE_URL not set — using local Excel storage (unchanged behavior).")

app = Flask(__name__)
gs.configure_session(app)  # HttpOnly, SameSite session cookie — identifies the user server-side

# CORS allowlist: comma-separated origins, e.g.
#   ALLOWED_ORIGINS=https://supralotto.pages.dev,http://127.0.0.1:8788
# Wildcard "*" is intentionally not supported here — browsers refuse to send
# credentialed (cookie) requests to a "*" origin, and this API relies on the
# session cookie to know which user is asking.
_allowed_origins = [o.strip() for o in os.environ.get(
    "ALLOWED_ORIGINS", "http://127.0.0.1:8788,http://localhost:8788,http://127.0.0.1:5500,http://localhost:5500"
).split(",") if o.strip()]
CORS(app, supports_credentials=True, origins=_allowed_origins)

UPLOAD_DIR = STORAGE_DIR / "uploads"
if not USE_D1:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------
# Module-level startup (runs whether launched via `python app.py` OR
# imported by gunicorn on Render/Railway — the `if __name__ == "__main__"`
# block at the bottom of this file only runs for the former, which meant
# production never got these on boot). Idempotent: safe to call every time
# a worker process imports this module.
# --------------------------------------------------------------------------
from google_sheets.settings_store_paths import APP_DB

logger.info("[DATABASE] Using database path: %s", APP_DB)
_is_cloud_container = bool(
    os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("RAILWAY_ENVIRONMENT")
)
if _is_cloud_container and not os.environ.get("SUPRALOTTO_DATA_DIR"):
    # This is the #1 cause of "Google Sheets connection disappears after
    # restart/redeploy": Render/Railway containers reset their local
    # filesystem to the image's baked-in state on every restart/redeploy
    # UNLESS a persistent Disk is attached and this app is told to use it.
    # Without SUPRALOTTO_DATA_DIR pointed at that disk's mount path, this
    # app.db (and the Excel workbooks) silently start over from empty on
    # every deploy — the connection wasn't "lost", it just never had
    # anywhere durable to live. Loud warning instead of a silent data-loss
    # surprise days/weeks later.
    logger.warning(
        "[DATABASE] Running on what looks like a cloud container (Render/Railway) "
        "but SUPRALOTTO_DATA_DIR is not set — %s is on the container's ephemeral "
        "filesystem and WILL be wiped on the next restart/redeploy, taking Google "
        "Sheets connections and local Excel history with it. Attach a persistent "
        "Disk and set SUPRALOTTO_DATA_DIR to its mount path (e.g. /var/data) to fix this.",
        APP_DB,
    )

if not USE_D1:
    mem.initialize_memory_container()
if not POSTGRES_ONLY_MODE or not USE_DATABASE:
    initialize_excel_storage()
if not POSTGRES_ONLY_MODE:
    from google_sheets import db as _gsdb
    _gsdb.initialize_db()
if not USE_D1 and not mem.get_active_model_version():
    mem.register_model_version("SupraLotto-IntelligentPick", "1.0", notes="Initial engine registration.")

if not POSTGRES_ONLY_MODE:
    _recovered = gs.recover_stuck_processing_items()
    if _recovered:
        logger.info("Recovered %s sync_queue item(s) stuck in 'processing' from a previous run.", _recovered)


def ok(data=None, **extra):
    payload = {"success": True}
    if data is not None:
        payload["data"] = data
    payload.update(extra)
    return jsonify(payload)


def fail(message: str, status: int = 400):
    return jsonify({"success": False, "error": message}), status


# --------------------------------------------------------------------------
# Admin gate — normal users never see or reach manual spreadsheet
# create/connect or storage-mode-change routes (per the "no manual setup"
# UX spec: Google connect -> automatic spreadsheet setup -> done, nothing
# else to click). Admin diagnostics/manual override stay available for
# whoever holds ADMIN_SECRET, sent as the X-Admin-Key header — simple
# shared-secret gate, no separate user-role system needed for a
# single-operator admin panel.
# --------------------------------------------------------------------------

def _login_credentials(scope):
    password = os.environ.get(f"SUPRALOTTO_{scope.upper()}_PASSWORD", "")
    username = os.environ.get("SUPRALOTTO_ADMIN_ID", "") if scope == "admin" else ""
    return username, password


def _login_grant(scope):
    username, password = _login_credentials(scope)
    if not password or (scope == "admin" and not username):
        return None
    secret = app.secret_key
    if isinstance(secret, str):
        secret = secret.encode()
    return hmac.digest(secret, f"{scope}\0{username}\0{password}".encode(), "sha256").hex()


def _has_login(scope):
    grant = _login_grant(scope)
    saved = session.get(f"supralotto_{scope}_grant", "")
    return bool(grant and hmac.compare_digest(grant, saved))


@app.route("/api/access/<scope>", methods=["GET", "POST", "DELETE"])
def access_login(scope):
    if scope not in {"site", "admin"}:
        return fail("Unknown login.", 404)
    if request.method == "GET":
        return ok({"authenticated": _has_login(scope)})
    if not request.is_json:
        return fail("JSON required.", 415)
    key = f"supralotto_{scope}_grant"
    if request.method == "DELETE":
        session.pop(key, None)
        return ok()
    grant = _login_grant(scope)
    if not grant:
        return fail("Login is unavailable. Contact the site administrator.", 503)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return fail("Invalid login request.", 400)
    username, password = _login_credentials(scope)
    password_ok = hmac.compare_digest(password.encode(), str(data.get("password", "")).encode())
    username_ok = hmac.compare_digest(username.encode(), str(data.get("id", "")).encode())
    if not password_ok or not username_ok:
        return fail("Invalid credentials.", 401)
    session[key] = grant
    return ok()


def _is_admin_request() -> bool:
    if _has_login("admin"):
        return True
    admin_secret = os.environ.get("ADMIN_SECRET", "").strip()
    if not admin_secret:
        return False  # no admin secret configured -> admin routes are fully disabled, not open
    provided = request.headers.get("X-Admin-Key", "")
    return bool(provided) and hmac.compare_digest(provided.encode(), admin_secret.encode())


def require_admin(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _is_admin_request():
            return fail("This action is only available in Advanced/Admin mode.", 403)
        return fn(*args, **kwargs)
    return wrapper


# NOTE: the old _try_sync_to_google() helper (Excel save -> best-effort
# single Google write, no queue, no memory sync, no prediction evaluation)
# is REMOVED. That entire save -> sync -> memory -> evaluate -> pattern
# refresh sequence now lives in ONE place — services/result_pipeline.py —
# so it's never duplicated across routes, and so a temporarily-unreachable
# Google Sheets write is durably queued and automatically retried instead
# of just being logged and forgotten.


# Runs the persistent sync queue if it's been a while since the last check.
# Render's free tier can put this service to sleep between requests, so a
# long-lived background thread can't be relied on to keep retrying queued
# items — instead, every incoming request opportunistically triggers a
# queue pass if enough time has elapsed, which is a good-enough substitute
# given the retry schedule's coarsest granularity is 1 minute anyway.
_last_queue_check = {"at": 0.0}
_QUEUE_CHECK_INTERVAL_SECONDS = 60


@app.before_request
def _enforce_site_access():
    path = request.path
    if request.method == "OPTIONS" or not path.startswith(("/api/", "/auth/")):
        return None
    if path in {"/api/cloudflare-health", "/api/health", "/api/access/site", "/api/access/admin"}:
        return None
    admin_only = ("/api/admin/", "/api/backups", "/api/download/", "/api/legacy/",
                  "/api/memory/backups", "/api/migration/", "/api/init")
    if path.startswith(admin_only):
        if not _is_admin_request():
            return fail("Admin login required.", 403)
    elif not (_has_login("site") or _is_admin_request()):
        return fail("Site login required.", 401)
    return None


@app.before_request
def _opportunistic_queue_tick():
    if POSTGRES_ONLY_MODE:
        disabled_prefixes = (
            "/api/google", "/auth/google", "/api/sync",
            "/api/migration/excel-to-google", "/api/admin/google-migration",
        )
        if request.path.startswith(disabled_prefixes):
            return fail("Google Sheets is disabled. SupraLotto uses PostgreSQL only.", 410)
        return None
    import time
    now = time.time()
    if now - _last_queue_check["at"] < _QUEUE_CHECK_INTERVAL_SECONDS:
        return
    _last_queue_check["at"] = now
    try:
        result_pipeline.process_due_sync_queue()
    except Exception as exc:
        logger.warning("Opportunistic sync queue tick failed (will retry on a later request): %s", exc)


@app.errorhandler(ExcelFileLockedError)
def handle_locked(e):
    return fail(str(e), 423)  # 423 Locked


@app.errorhandler(ValidationError)
def handle_validation(e):
    return fail(str(e), 422)


@app.errorhandler(ExcelStorageError)
def handle_storage_error(e):
    return fail(str(e), 500)


# --------------------------------------------------------------------------
# Health / init
# --------------------------------------------------------------------------

@app.route("/", methods=["GET"])
def api_root():
    # This backend serves JSON only — no HTML. The frontend (index.html,
    # supralotto-admin.html) is a separate static deployment on Cloudflare
    # Pages that talks to this API over REST. See DEPLOYMENT.md.
    return ok({"service": "SupraLotto API", "status": "running", "docs": "See DEPLOYMENT.md"})


@app.route("/api/health", methods=["GET"])
def health():
    return ok({"status": "running", "storage_dir": str(STORAGE_DIR)})


@app.route("/api/init", methods=["POST"])
def init_storage():
    result = initialize_excel_storage()
    return ok(result)


@app.route("/api/validate", methods=["GET"])
def validate():
    return ok(validate_excel_files())


# --------------------------------------------------------------------------
# Lotto
# --------------------------------------------------------------------------

@app.route("/api/lotto/games", methods=["GET"])
def lotto_games():
    return ok(lotto.LOTTO_GAMES)


@app.route("/api/lotto/results", methods=["GET"])
def lotto_results_get():
    return ok(lotto.get_lotto_results(
        game_name=request.args.get("game_name"),
        start_date=request.args.get("start_date"),
        end_date=request.args.get("end_date"),
    ))


@app.route("/api/lotto/results", methods=["POST"])
def lotto_results_post():
    # Request-level timing (see backend/services/result_pipeline.py's
    # PERFORMANCE comment for the full before/after analysis) — logs
    # Request Received -> Validation/Session -> Pipeline (Excel save only,
    # now that stages 2-5 are backgrounded) -> Response Sent, in ms.
    import time
    t_received = time.perf_counter()
    data = request.get_json(force=True) or {}
    uid = gs.current_user_id()
    t_validated = time.perf_counter()
    result = result_pipeline.process_lotto_result(uid, data)
    t_pipeline_done = time.perf_counter()
    response = ok(result["record"], google_sync=result["google_sync"], memory_sync=result.get("memory_sync"),
                  predictions_evaluated=result.get("predictions_evaluated"), patterns_refreshed=result.get("patterns_refreshed"))
    t_response_ready = time.perf_counter()
    logger.info(
        "[perf] POST /api/lotto/results request=%.1fms excel_save=%.1fms serialize=%.1fms TOTAL=%.1fms",
        (t_validated - t_received) * 1000, (t_pipeline_done - t_validated) * 1000,
        (t_response_ready - t_pipeline_done) * 1000, (t_response_ready - t_received) * 1000,
    )
    return response


@app.route("/api/lotto/results/<record_id>", methods=["PUT"])
def lotto_results_update(record_id):
    data = request.get_json(force=True) or {}
    updated = lotto.update_lotto_result(record_id, data, game_name=data.get("Game Name"))
    if not updated:
        return fail(f"Record {record_id} not found.", 404)
    return ok({"record_id": record_id, "updated": True})


@app.route("/api/lotto/results/<record_id>", methods=["DELETE"])
def lotto_results_delete(record_id):
    game_name = request.args.get("game_name")
    deleted = lotto.delete_lotto_result(record_id, game_name=game_name, soft_delete=True)
    if not deleted:
        return fail(f"Record {record_id} not found.", 404)
    return ok({"record_id": record_id, "status": "Deleted"})


# --------------------------------------------------------------------------
# Color Games
# --------------------------------------------------------------------------

@app.route("/api/color-games/results", methods=["GET"])
def color_results_get():
    # Scoped to the current server-side session identity — never a
    # frontend-supplied user id (there is no such param here at all).
    uid = gs.current_user_id()
    logger.info("[COLOR READ] Request received")
    logger.info("[COLOR READ] Session user ID: %s", uid)
    from storage.excel_manager import COLOR_GAMES_FILE as _cg_file
    logger.info("[COLOR READ] Storage backend: Excel (openpyxl) at %s", _cg_file)
    rows = color_games.get_color_game_results(
        platform=request.args.get("platform"),
        game_name=request.args.get("game_name"),
        start_date=request.args.get("start_date"),
        end_date=request.args.get("end_date"),
        result_sheet=request.args.get("result_sheet"),
        user_id=uid,
    )
    logger.info("[COLOR READ] Response record count: %s", len(rows))
    return ok(rows)


@app.route("/api/color-games/results", methods=["DELETE"])
def color_results_clear_all():
    """'Clear History' — soft-deletes every non-deleted row for the current
    session's user_id only. Requires the frontend to have already shown its
    own confirmation dialog; this route itself performs the deletion
    unconditionally once called."""
    uid = gs.current_user_id()
    logger.info("[COLOR CLEAR] User ID: %s", uid)
    cleared = color_games.delete_all_color_game_results(user_id=uid, result_sheet=request.args.get("result_sheet"))
    logger.info("[COLOR CLEAR] Rows cleared: %s", cleared)
    return ok({"cleared": cleared})


@app.route("/api/color-games/results", methods=["POST"])
def color_results_post():
    import time
    logger.info("[COLOR SAVE] Request received")
    t_received = time.perf_counter()
    data = request.get_json(force=True) or {}
    uid = gs.current_user_id()
    logger.info("[COLOR SAVE] Session user ID: %s", uid)
    if not isinstance(data, dict):
        return fail("Expected a JSON object.", 400)
    game_name_in = str(data.get("Game Name", "")).strip().lower()
    palettes = {
        "color games": {"R", "B", "G", "Y", "W", "P", "RED", "BLUE", "GREEN", "YELLOW", "WHITE", "PINK"},
        "pula puti": {"R", "W", "GO", "RED", "WHITE", "PULA", "PUTI"},
    }
    if game_name_in in {"pulaputi", "red white", "red/white"}:
        game_name_in = "pula puti"
    allowed = palettes.get(game_name_in)
    if allowed is not None:
        dice = [str(data.get(f"Dice {index}", "")).strip().upper() for index in (1, 2, 3)]
        if any(color not in allowed for color in dice):
            return fail("Submit three valid colors for the selected game.", 400)
    t_validated = time.perf_counter()
    # NOTE: process_color_game_result() raises ExcelStorageError/ValidationError
    # (caught by the errorhandlers registered above) if the actual database
    # insert itself fails/is a duplicate — this route only ever reaches the
    # "ok(...)" response below once that insert has genuinely committed, so
    # a 200 here always means a permanent record was created. Anything that
    # goes wrong AFTER that (Google Sheets sync, memory sync) runs in the
    # background and is reported via google_sync/pending sync status, never
    # by turning this response into an error.
    result = result_pipeline.process_color_game_result(uid, data, result_sheet=data.get("Result Sheet"))
    t_pipeline_done = time.perf_counter()
    logger.info("[COLOR SAVE] Record written — Record ID: %s, User ID on row: %s",
                result["record"].get("Record ID"), result["record"].get("User ID"))
    response = ok(result["record"], google_sync=result["google_sync"], memory_sync=result.get("memory_sync"),
                  predictions_evaluated=result.get("predictions_evaluated"), patterns_refreshed=result.get("patterns_refreshed"),
                  sheets_sync_status="disabled",
                  evaluation=result.get("evaluation"), stats=result.get("stats"))
    t_response_ready = time.perf_counter()
    logger.info(
        "[perf] POST /api/color-games/results request=%.1fms excel_save=%.1fms serialize=%.1fms TOTAL=%.1fms",
        (t_validated - t_received) * 1000, (t_pipeline_done - t_validated) * 1000,
        (t_response_ready - t_pipeline_done) * 1000, (t_response_ready - t_received) * 1000,
    )
    return response


def _leaderboard_pagination_args():
    """Shared limit/offset parsing for all leaderboard routes — default 10,
    max 50 per page (never the full history in one response), offset >= 0."""
    limit = min(max(int(request.args.get("limit", 10) or 10), 1), 50)
    offset = max(int(request.args.get("offset", 0) or 0), 0)
    return limit, offset


@app.route("/api/leaderboard/color-games", methods=["GET"])
def leaderboard_color_games():
    """Nationwide Color Games leaderboard — real WIN rows across ALL users,
    not scoped to the current session, paginated via ?limit=&offset=. See
    services/leaderboard_service.py for the exact field mapping; usernames
    are masked server-side before this ever returns, so no other user's
    real username is ever sent to the browser. Response data shape:
    {records, total, has_more}."""
    from services.leaderboard_service import get_color_game_leaderboard
    limit, offset = _leaderboard_pagination_args()
    return ok(get_color_game_leaderboard(limit=limit, offset=offset))


@app.route("/api/leaderboard/lotto", methods=["GET"])
def leaderboard_lotto():
    """Nationwide Lotto leaderboard — real full-match predictions across
    ALL users, paginated via ?limit=&offset=. Only populated when
    DATABASE_URL is set (see leaderboard_service.get_lotto_leaderboard's
    docstring for why Excel-only mode has no equivalent per-user pick data
    source) — returns an empty page rather than fabricated entries when
    unavailable. Response data shape: {records, total, has_more}."""
    from services.leaderboard_service import get_lotto_leaderboard
    limit, offset = _leaderboard_pagination_args()
    return ok(get_lotto_leaderboard(limit=limit, offset=offset))


@app.route("/api/leaderboard", methods=["GET"])
def leaderboard_unified():
    """Unified leaderboard route: GET /api/leaderboard?game_type=color|lotto&limit=10&offset=0.
    Thin alias over the two dedicated routes above (kept for API-shape
    compliance with the pagination spec) — same underlying service
    functions, same {records, total, has_more} response shape."""
    game_type = str(request.args.get("game_type", "color") or "color").strip().lower()
    limit, offset = _leaderboard_pagination_args()
    if game_type in ("lotto", "lottery"):
        from services.leaderboard_service import get_lotto_leaderboard
        return ok(get_lotto_leaderboard(limit=limit, offset=offset))
    from services.leaderboard_service import get_color_game_leaderboard
    return ok(get_color_game_leaderboard(limit=limit, offset=offset))


@app.route("/api/color-games/stats", methods=["GET"])
def color_results_stats():
    """
    Backend-authoritative Rounds/Wins/Losses/Win Rate — always recomputed
    fresh from persisted rows (never a frontend array). Called after every
    save (immediate) and on every page load/F5 (loadColorGameHistory()),
    so both paths always agree with each other and with the database.
    """
    return ok(color_games.compute_color_game_stats(
        platform=request.args.get("platform", "Casino Plus"),
        game_name=request.args.get("game_name", "Color Games"),
        result_sheet=request.args.get("result_sheet"),
        user_id=gs.current_user_id(),
    ))


@app.route("/api/color-games/smart-pick", methods=["GET"])
def color_games_smart_pick():
    """Generate an adaptive Smart Pick from the user's persisted history.

    The model learns only from completed rounds: recent color movement,
    same-position transitions, momentum/gaps, and the historical hit rate of
    earlier picks. More saved rounds therefore produce a better-calibrated
    ranking without claiming that a random game becomes deterministic.
    """
    uid = gs.current_user_id()
    rows = color_games.get_color_game_results(
        platform=request.args.get("platform", "Casino Plus"),
        game_name=request.args.get("game_name", "Color Games"),
        user_id=uid,
        **({"limit": 100} if USE_D1 else {}),
    )
    if not rows:
        return fail("Save at least one Color Game result before generating a Smart Pick.", 404)

    from services.gemini_color_picker import generate_gemini_color_pick

    game_name_param = request.args.get("game_name", "Color Games")
    # ══════════════════════════════════════════════════════════════════
    # GAME MODE SEPARATION CONTRACT — read this before editing anything
    # below `is_two_color_game`.
    #
    # Color Games and Pula Puti are DIFFERENT games with DIFFERENT
    # strategies. They share this one Python function purely to avoid
    # duplicating the ~600 lines of movement/transition/scoring plumbing —
    # but every piece of STRATEGY (which techniques fire, which weights
    # apply, what gets shown) MUST be explicitly gated by `is_two_color_game`
    # so a change meant for one game can never silently leak into the
    # other. Currently gated, independently, per game:
    #   • color_ids / COLOR_LABELS / aliases      (this block)
    #   • weight_presets                          (WEIGHT_PRESETS_BY_GAME)
    #   • Technique #2 "Hot vs. Cold Colors"       (disabled for Pula Puti)
    #   • Slot 3 pick engine                       (Pula Puti: dedicated
    #                                                "10 Strategies" engine;
    #                                                Color Games: same
    #                                                Top-8 engine as slots 1-2)
    #   • Hot/Cold badges on Smart Pick circles    (hidden for Pula Puti)
    #   • Hot/Cold/Overdue in the Hot & Cold table (frontend, gated by
    #                                                CG_GAME_NAME there)
    #
    # RULE: if a request says "change X for Pula Puti", the edit goes
    # inside an `if is_two_color_game:` branch (or a Pula-Puti-only dict
    # key like WEIGHT_PRESETS_BY_GAME["pula_puti"]). It NEVER edits the
    # shared/default path that Color Games also runs through, unless the
    # request explicitly says to change both.
    # ══════════════════════════════════════════════════════════════════
    is_two_color_game = game_name_param.strip().lower() in ("pula puti", "pulaputi", "red white", "red/white")
    if is_two_color_game:
        # Pula Puti has 3 real outcomes: Pula (Red), Puti (White), and the
        # yellow "GO" wheel logo — a distinct 3rd result, not a Color Games
        # yellow. Kept as its own id ("GO") so it never overlaps with or
        # pollutes the 6-color Color Games palette.
        color_ids = ("R", "W", "GO")
        COLOR_LABELS = {"R": "Pula", "W": "Puti", "GO": "Go"}
        aliases = {"pula": "R", "red": "R", "puti": "W", "white": "W", "go": "GO"}
    else:
        color_ids = ("R", "B", "G", "Y", "W", "P")
        COLOR_LABELS = {"R": "Red", "B": "Blue", "G": "Green", "Y": "Yellow", "W": "White", "P": "Pink"}
        aliases = {"red": "R", "blue": "B", "green": "G", "yellow": "Y", "white": "W", "pink": "P"}

    def color_id(value):
        raw = str(value or "").strip()
        upper = raw.upper()
        return upper if upper in color_ids else aliases.get(raw.lower())

    def row_key(row):
        return (str(row.get("Result Date", "")), str(row.get("Result Time", "")), str(row.get("Date Saved", "")))

    history = []
    for row in sorted(rows, key=row_key):
        dice = [color_id(row.get(f"Dice {i}")) for i in range(1, 4)]
        dice = [value for value in dice if value]
        if len(dice) == 3:
            history.append({
                "dice": dice,
                "picks": [color_id(row.get(f"AI Pick {i}")) for i in range(1, 4)],
                "strategy": str(row.get("Strategy") or ""),
            })
    if not history:
        return fail("No valid three-color result is available for Smart Pick.", 404)

    # Color Games only: schedule one full-history mastery pass per day. It is
    # intentionally fire-and-forget, so Smart Pick response latency stays
    # independent of the overnight analytics refresh.
    daily_master = ({"status": "not_applicable"} if is_two_color_game else
                    _schedule_daily_color_master(uid, request.args.get("platform", "Casino Plus"), game_name_param, len(history)))

    latest = history[-1]["dice"]
    # First-die tie-break matches the web app's established streak rule.
    streak_color = max(dict.fromkeys(latest), key=latest.count)
    streak_count = 1
    for round_data in reversed(history[:-1]):
        if streak_color not in round_data["dice"]:
            break
        streak_count += 1

    n = len(history)
    movement = {c: 0.0 for c in color_ids}
    position_movement = {c: 0.0 for c in color_ids}
    recent_presence = {c: 0.0 for c in color_ids}
    gaps = {c: n for c in color_ids}
    attempts = {c: 0 for c in color_ids}
    hits = {c: 0 for c in color_ids}

    # Learn first-order movement from any color in one round to colors in
    # the next. Recent transitions receive more weight than old transitions.
    transitions = {c: {target: 0.0 for target in color_ids} for c in color_ids}
    position_transitions = [{c: {target: 0.0 for target in color_ids} for c in color_ids} for _ in range(3)]
    for index in range(1, n):
        previous = history[index - 1]["dice"]
        current = history[index]["dice"]
        recency_weight = 0.94 ** (n - 1 - index)
        for source in set(previous):
            for target in current:
                transitions[source][target] += recency_weight
        for position in range(3):
            position_transitions[position][previous[position]][current[position]] += recency_weight

    for source in set(latest):
        total = sum(transitions[source].values())
        if total:
            for target in color_ids:
                movement[target] += transitions[source][target] / total
    for position, source in enumerate(latest):
        total = sum(position_transitions[position][source].values())
        if total:
            for target in color_ids:
                position_movement[target] += position_transitions[position][source][target] / total

    # Exponentially weighted recent presence plus absence gap. A color's
    # earlier Smart Pick results form a smoothed per-color learning signal.
    for age, round_data in enumerate(reversed(history)):
        weight = 0.86 ** age
        for color in set(round_data["dice"]):
            recent_presence[color] += weight
            if gaps[color] == n:
                gaps[color] = age
        actual = round_data["dice"]
        for predicted in [p for p in round_data["picks"] if p]:
            attempts[predicted] += 1
            if predicted in actual:
                hits[predicted] += 1

    def normalized(values):
        low, high = min(values.values()), max(values.values())
        span = high - low
        return {key: ((value - low) / span if span else 0.5) for key, value in values.items()}

    movement_n = normalized(movement)
    position_n = normalized(position_movement)
    recent_n = normalized(recent_presence)
    gap_n = normalized({c: min(gaps[c], 12) for c in color_ids})
    learned_n = normalized({c: (hits[c] + 1) / (attempts[c] + 2) for c in color_ids})

    # Transition signals gain influence as the sample grows; the smoothed
    # historical-hit component starts small and becomes useful over time.
    maturity = min(1.0, n / 60.0)

    # ------------------------------------------------------------------
    # AUTO-OPTIMIZATION: instead of fixed signal weights, backtest a small
    # set of weight presets against this user's own saved history (walk-
    # forward: for each past round, would THIS weight combo have picked a
    # color that hit?) and automatically select whichever preset scored
    # best. Falls back to the original balanced preset when there isn't
    # enough history yet (< 8 rounds) to backtest meaningfully. Re-runs on
    # every request, so it adapts automatically as new rounds are saved —
    # no manual tuning required.
    # ------------------------------------------------------------------
    # PER-GAME STRATEGY CONFIG — Color Games and Pula Puti are DIFFERENT
    # games and are kept as SEPARATE, independently-editable config
    # blocks. Editing one game's presets below never touches the other's.
    #
    # "overdue" preset (weighted toward "a color is due after N absent
    # rounds") is RESTORED for Color Games only, per request. Pula Puti
    # deliberately has no overdue preset — do not add one back there.
    # ------------------------------------------------------------------
    WEIGHT_PRESETS_BY_GAME = {
        "pula_puti": {
            "balanced": {"movement": 0.27, "position": 0.12, "recent": 0.18, "gap": 0.12, "learned": 0.11},
            "momentum": {"movement": 0.38, "position": 0.16, "recent": 0.14, "gap": 0.08, "learned": 0.06},
            "streaky":  {"movement": 0.18, "position": 0.08, "recent": 0.34, "gap": 0.10, "learned": 0.10},
            "learned":  {"movement": 0.18, "position": 0.08, "recent": 0.14, "gap": 0.10, "learned": 0.34},
        },
        "color_games": {
            "balanced": {"movement": 0.27, "position": 0.12, "recent": 0.18, "gap": 0.12, "learned": 0.11},
            "momentum": {"movement": 0.38, "position": 0.16, "recent": 0.14, "gap": 0.08, "learned": 0.06},
            "streaky":  {"movement": 0.18, "position": 0.08, "recent": 0.34, "gap": 0.10, "learned": 0.10},
            "overdue":  {"movement": 0.20, "position": 0.10, "recent": 0.14, "gap": 0.32, "learned": 0.10},
            "learned":  {"movement": 0.18, "position": 0.08, "recent": 0.14, "gap": 0.10, "learned": 0.34},
        },
    }
    weight_presets = WEIGHT_PRESETS_BY_GAME["pula_puti" if is_two_color_game else "color_games"]
    maturity_bonus = {"movement": 0.13, "position": 0.08, "recent": 0.0, "gap": 0.0, "learned": 0.09}

    def score_color_at(color, mv, pos, rec, gp, ln, weights):
        return (
            mv[color] * (weights["movement"] + maturity_bonus["movement"] * maturity)
            + pos[color] * (weights["position"] + maturity_bonus["position"] * maturity)
            + rec[color] * (weights["recent"] + maturity_bonus["recent"] * maturity)
            + gp[color] * (weights["gap"] + maturity_bonus["gap"] * maturity)
            + ln[color] * (weights["learned"] + maturity_bonus["learned"] * maturity)
        )

    BACKTEST_MIN_ROUNDS = 8
    best_preset_name, best_preset_weights = "balanced", weight_presets["balanced"]
    # Python Workers have a small CPU budget. The repeated walk-forward
    # replay is quadratic in history length and is not needed for the
    # per-round ranking on D1. Keep it for the server deployment only.
    if n >= BACKTEST_MIN_ROUNDS and not USE_D1:
        preset_hits = {name: 0 for name in weight_presets}
        preset_trials = {name: 0 for name in weight_presets}
        backtest_start = max(1, n - 30)  # cap backtest window for speed/recency
        for cut in range(backtest_start, n):
            past = history[:cut]
            actual_next = history[cut]["dice"]
            past_latest = past[-1]["dice"]
            past_streak_color = max(dict.fromkeys(past_latest), key=past_latest.count)

            # Recompute the four base signals as of this point in time only.
            p_movement = {c: 0.0 for c in color_ids}
            p_position = {c: 0.0 for c in color_ids}
            p_recent = {c: 0.0 for c in color_ids}
            p_gaps = {c: cut for c in color_ids}
            p_trans = {c: {t: 0.0 for t in color_ids} for c in color_ids}
            p_pos_trans = [{c: {t: 0.0 for t in color_ids} for c in color_ids} for _ in range(3)]
            for idx in range(1, cut):
                prev_d, cur_d = past[idx - 1]["dice"], past[idx]["dice"]
                w = 0.94 ** (cut - 1 - idx)
                for s in set(prev_d):
                    for t in cur_d:
                        p_trans[s][t] += w
                for pos_i in range(3):
                    p_pos_trans[pos_i][prev_d[pos_i]][cur_d[pos_i]] += w
            for s in set(past_latest):
                tot = sum(p_trans[s].values())
                if tot:
                    for t in color_ids:
                        p_movement[t] += p_trans[s][t] / tot
            for pos_i, s in enumerate(past_latest):
                tot = sum(p_pos_trans[pos_i][s].values())
                if tot:
                    for t in color_ids:
                        p_position[t] += p_pos_trans[pos_i][s][t] / tot
            for age, rd in enumerate(reversed(past)):
                w = 0.86 ** age
                for c in set(rd["dice"]):
                    p_recent[c] += w
                    if p_gaps[c] == cut:
                        p_gaps[c] = age
            p_mv_n, p_pos_n, p_rec_n = normalized(p_movement), normalized(p_position), normalized(p_recent)
            p_gap_n = normalized({c: min(p_gaps[c], 12) for c in color_ids})
            p_learned_n = learned_n  # stable long-run signal; reused for speed

            for name, weights in weight_presets.items():
                candidates = [c for c in color_ids if c != past_streak_color]
                ranked_bt = sorted(
                    candidates,
                    key=lambda c: score_color_at(c, p_mv_n, p_pos_n, p_rec_n, p_gap_n, p_learned_n, weights),
                    reverse=True,
                )[:2]
                bt_pick = [past_streak_color, *ranked_bt]
                preset_trials[name] += 1
                if any(p in actual_next for p in bt_pick):
                    preset_hits[name] += 1

        best_preset_name = max(weight_presets, key=lambda name: preset_hits[name] / max(1, preset_trials[name]))
        best_preset_weights = weight_presets[best_preset_name]

    scores = {}
    for color in color_ids:
        scores[color] = score_color_at(color, movement_n, position_n, recent_n, gap_n, learned_n, best_preset_weights)

    # ------------------------------------------------------------------
    # AUTOMATIC PATTERN BOOSTER: detects colors currently riding a
    # statistically strong recurring pattern — same-position triples
    # (a color repeating in the SAME dice slot across consecutive rounds,
    # not just anywhere in the round), and pair co-occurrence spikes (two
    # colors that keep landing in the same round together far more than
    # random chance) — and gives their score an automatic multiplicative
    # boost. Runs on every request, no manual trigger; strength scales
    # with how much history has been saved and how strong/repeated the
    # pattern actually is, so it can never overpower the core signals on
    # a thin sample.
    # ------------------------------------------------------------------
    boosted_colors = []
    if n >= 6:
        recent_window = history[-min(n, 40):]
        window_n = len(recent_window)

        # Same-position triple/streak strength: for each color, the
        # longest current run of appearing in the SAME dice position
        # across the most recent rounds (stronger signal than "anywhere
        # in the round", which streak_color/streak_count already covers).
        position_streak = {c: 0 for c in color_ids}
        for pos in range(3):
            run_color, run_len = None, 0
            for rd in reversed(recent_window):
                c = rd["dice"][pos]
                if c == run_color:
                    run_len += 1
                elif run_color is None:
                    run_color, run_len = c, 1
                else:
                    break
            if run_color and run_len >= 2:
                position_streak[run_color] = max(position_streak[run_color], run_len)

        # Pair co-occurrence spike: colors that appear together in the
        # same round far more often than the base rate would predict.
        pair_counts = {}
        color_counts = {c: 0 for c in color_ids}
        for rd in recent_window:
            uniq = set(rd["dice"])
            for c in uniq:
                color_counts[c] += 1
            for a in uniq:
                for b in uniq:
                    if a < b:
                        pair_counts[(a, b)] = pair_counts.get((a, b), 0) + 1
        expected_rate = {c: color_counts[c] / window_n for c in color_ids}
        pair_boost = {c: 0.0 for c in color_ids}
        for (a, b), count in pair_counts.items():
            observed_rate = count / window_n
            expected_joint = expected_rate[a] * expected_rate[b]
            if expected_joint > 0 and observed_rate > expected_joint * 1.6 and count >= 3:
                lift = min(observed_rate / expected_joint, 3.0)
                pair_boost[a] = max(pair_boost[a], lift)
                pair_boost[b] = max(pair_boost[b], lift)

        maturity_cap = 0.12 + 0.10 * maturity  # booster ceiling grows slightly with more history, stays modest
        for color in color_ids:
            multiplier = 1.0
            reasons_for_color = []
            if position_streak[color] >= 2:
                strength = min(position_streak[color] / 5.0, 1.0)
                multiplier += maturity_cap * 0.6 * strength
                reasons_for_color.append(f"same-slot streak x{position_streak[color]}")
            if pair_boost[color] > 1.6:
                strength = min((pair_boost[color] - 1.0) / 2.0, 1.0)
                multiplier += maturity_cap * 0.4 * strength
                reasons_for_color.append("pair co-occurrence spike")
            if multiplier > 1.0:
                scores[color] *= multiplier
                boosted_colors.append({"color": color, "multiplier": round(multiplier, 3), "reasons": reasons_for_color})

    # ------------------------------------------------------------------
    # INTELLIGENT PICKER — Color Pattern Techniques
    #
    # Color Games: all 10 techniques active (drives picks 2 & 3; pick 1 is
    #              the reserved Win Streak slot and is NOT scored here).
    # Pula Puti:   8 techniques active — #2 Hot vs. Cold, #7 Gap Analysis
    #              and #10 Breakout Prediction are held neutral (0.5), so
    #              no Hot/Cold and no overdue-based reasoning ever applies
    #              there. The two games stay strictly separate.
    #
    #  1. Last-Result Tracking   — avoid continuing the current streak
    #  2. Hot vs. Cold Colors    — favor the color running hottest recently
    #                              (COLOR GAMES ONLY)
    #  3. Mirror Pattern         — detect a repeating A→B→A style cycle
    #  4. Odd-Even Distribution  — detect parity bias, expect a parity flip
    #  5. Cluster Break          — after 3+ same-color rounds, favor a
    #                              different "breaker" color
    #  6. Alternating Rhythm     — detect a tight A→B→A→B 2-color cycle
    #  7. Gap Analysis           — a color with a consistent return-gap is
    #                              "due" once that many rounds have passed
    #                              (COLOR GAMES ONLY)
    #  8. Weighted Probability   — overall frequency weight across a wider
    #                              (30-round) window
    #  9. Cycle Mapping          — map a 20–30 round window for the
    #                              longest-repeating sub-cycle and predict
    #                              its next expected color
    # 10. Breakout Prediction    — a color absent far longer than its usual
    #                              gap is treated as a breakout candidate
    #                              (COLOR GAMES ONLY)
    # ------------------------------------------------------------------
    def majority_color(dice):
        return max(dict.fromkeys(dice), key=dice.count)

    recent_majorities = [majority_color(rd["dice"]) for rd in history[-15:]]
    wide_majorities = [majority_color(rd["dice"]) for rd in history[-30:]]  # for weighted prob / cycle mapping
    # UNIFIED PICKING: all 3 output slots now come from the SAME Top-10
    # Color Pattern Techniques engine — there is no more reserved "streak"
    # slot. candidates spans every color in this game's universe (streak_color
    # is no longer excluded), so the 1st and 3rd picks go through the exact
    # same process as the 2nd pick did before.
    candidates = list(color_ids)
    technique_scores = {c: {} for c in candidates}
    fired_techniques = []

    # 1) Last-Result Tracking: penalize colors that just appeared in the
    #    latest round (anti-repeat / anticipate a shift away from them).
    just_appeared = set(latest)
    for c in candidates:
        technique_scores[c]["last_result"] = 0.3 if c in just_appeared else 1.0
    if streak_count >= 2:
        fired_techniques.append(f"Last-Result Tracking: {COLOR_LABELS.get(streak_color, streak_color)} on a {streak_count}-round streak — favoring a shift")

    # 2) Hot vs. Cold Colors: favor whichever candidate is running hottest
    #    over the last 10 rounds (frequency-based). DISABLED for Pula Puti
    #    per request — Pula Puti no longer uses any Hot/Cold-based
    #    reasoning anywhere in its picks; Color Games keeps this untouched.
    if is_two_color_game:
        for c in candidates:
            technique_scores[c]["hot_cold"] = 0.5  # neutral — contributes nothing either way
    else:
        last10 = recent_majorities[-10:] if len(recent_majorities) >= 1 else []
        hot_counts = {c: last10.count(c) for c in candidates}
        max_hot = max(hot_counts.values()) if hot_counts else 0
        for c in candidates:
            technique_scores[c]["hot_cold"] = (hot_counts[c] / max_hot) if max_hot > 0 else 0.5
        if max_hot > 0:
            hottest = max(hot_counts, key=lambda c: hot_counts[c])
            fired_techniques.append(f"Hot vs. Cold: {COLOR_LABELS.get(hottest, hottest)} is hottest ({hot_counts[hottest]}/{len(last10)} recent rounds)")

    # 3) Mirror Pattern: detect an A→B→A (or A→B→C→A) repeating cycle in
    #    the recent majority-color sequence and predict the next value.
    mirror_predicted = None
    for cycle_len in (2, 3):
        if len(recent_majorities) >= cycle_len * 2:
            tail = recent_majorities[-cycle_len:]
            prior = recent_majorities[-cycle_len * 2:-cycle_len]
            if tail == prior:
                mirror_predicted = recent_majorities[-cycle_len]
                break
    for c in candidates:
        technique_scores[c]["mirror"] = 1.0 if c == mirror_predicted else 0.4
    if mirror_predicted:
        fired_techniques.append(f"Mirror Pattern: cycle detected — expecting {COLOR_LABELS.get(mirror_predicted, mirror_predicted)} to repeat")

    # 4) Odd-Even Distribution: assign parity by color_ids index, check for
    #    a run of same-parity results, and favor a flip to the other parity.
    parity_of = {c: i % 2 for i, c in enumerate(color_ids)}
    recent_parities = [parity_of[c] for c in recent_majorities[-6:]]
    parity_bias = None
    if len(recent_parities) >= 3 and len(set(recent_parities[-3:])) == 1:
        parity_bias = recent_parities[-1]
    for c in candidates:
        if parity_bias is not None:
            technique_scores[c]["odd_even"] = 1.0 if parity_of[c] != parity_bias else 0.3
        else:
            technique_scores[c]["odd_even"] = 0.5
    if parity_bias is not None:
        fired_techniques.append(f"Odd-Even Distribution: {'odd' if parity_bias else 'even'}-biased for 3+ rounds — expecting a flip")

    # 5) Cluster Break: after 3+ consecutive same-color rounds, strongly
    #    favor any different "breaker" color.
    cluster_len = 0
    if recent_majorities:
        cluster_color = recent_majorities[-1]
        for m in reversed(recent_majorities):
            if m == cluster_color:
                cluster_len += 1
            else:
                break
    for c in candidates:
        technique_scores[c]["cluster_break"] = 1.0 if (cluster_len >= 3 and c != recent_majorities[-1]) else 0.5
    if cluster_len >= 3:
        fired_techniques.append(f"Cluster Break: {COLOR_LABELS.get(recent_majorities[-1], recent_majorities[-1])} clustered {cluster_len}x — favoring a breaker color")

    # 6) Alternating Rhythm: detect a tight 2-color A→B→A→B ping-pong over
    #    the last 4 rounds and predict the next value in that rhythm.
    alternating_predicted = None
    if len(recent_majorities) >= 4:
        last4 = recent_majorities[-4:]
        if last4[0] == last4[2] and last4[1] == last4[3] and last4[0] != last4[1]:
            alternating_predicted = last4[0]  # rhythm continues: ...A,B,A,B -> A next
    for c in candidates:
        technique_scores[c]["alternating_rhythm"] = 1.0 if c == alternating_predicted else 0.4
    if alternating_predicted:
        fired_techniques.append(f"Alternating Rhythm: A→B ping-pong detected — expecting {COLOR_LABELS.get(alternating_predicted, alternating_predicted)} next")

    # 7) Gap Analysis: for each color, measure the gaps (in rounds) between
    #    its past appearances. If those gaps are consistent, and the current
    #    gap since its last appearance has reached that average, it's "due".
    #    COLOR GAMES ONLY — Pula Puti deliberately has no overdue-based
    #    reasoning; it stays neutral there so this can never leak across.
    gap_due = {}
    if not is_two_color_game:
        for c in candidates:
            appearance_idxs = [i for i, m in enumerate(wide_majorities) if m == c]
            if len(appearance_idxs) >= 3:
                gaps_between = [appearance_idxs[i] - appearance_idxs[i - 1] for i in range(1, len(appearance_idxs))]
                avg_gap = sum(gaps_between) / len(gaps_between)
                gap_variance = sum(abs(g - avg_gap) for g in gaps_between) / len(gaps_between)
                current_gap = (len(wide_majorities) - 1) - appearance_idxs[-1]
                is_consistent = gap_variance <= max(1.5, avg_gap * 0.4)
                is_due = is_consistent and current_gap >= avg_gap - 1
                gap_due[c] = (is_due, avg_gap, current_gap)
        for c in candidates:
            technique_scores[c]["gap_analysis"] = 1.0 if gap_due.get(c, (False,))[0] else 0.5
        due_colors = [c for c, v in gap_due.items() if v[0]]
        if due_colors:
            best_due = max(due_colors, key=lambda c: gap_due[c][2] - gap_due[c][1])
            fired_techniques.append(f"Gap Analysis: {COLOR_LABELS.get(best_due, best_due)} has a consistent ~{gap_due[best_due][1]:.1f}-round gap and is due")
    else:
        for c in candidates:
            technique_scores[c]["gap_analysis"] = 0.5  # neutral — contributes nothing either way

    # 8) Weighted Probability: overall frequency weight across the wider
    #    30-round window — simple base-rate signal, not recency-biased.
    wide_n = len(wide_majorities)
    freq_weight = {c: (wide_majorities.count(c) / wide_n) if wide_n else 0 for c in candidates}
    max_freq = max(freq_weight.values()) if freq_weight else 0
    for c in candidates:
        technique_scores[c]["weighted_probability"] = (freq_weight[c] / max_freq) if max_freq > 0 else 0.5
    if max_freq > 0:
        top_freq_color = max(freq_weight, key=lambda c: freq_weight[c])
        fired_techniques.append(f"Weighted Probability: {COLOR_LABELS.get(top_freq_color, top_freq_color)} has the highest {wide_n}-round frequency weight")

    # 9) Cycle Mapping: scan the wide window for the longest sub-sequence
    #    (length 2-5) that repeats at least twice back-to-back, and predict
    #    the color that would come next in that mapped cycle.
    cycle_predicted = None
    cycle_len_found = 0
    for clen in range(5, 1, -1):
        if len(wide_majorities) >= clen * 2:
            tail = wide_majorities[-clen:]
            prior = wide_majorities[-clen * 2:-clen]
            if tail == prior:
                cycle_predicted = wide_majorities[-clen]
                cycle_len_found = clen
                break
    for c in candidates:
        technique_scores[c]["cycle_mapping"] = 1.0 if c == cycle_predicted else 0.4
    if cycle_predicted:
        fired_techniques.append(f"Cycle Mapping: a {cycle_len_found}-round repeating cycle maps to {COLOR_LABELS.get(cycle_predicted, cycle_predicted)} next")

    # 10) Breakout Prediction: a color absent far longer than its own
    #     typical gap is flagged as an overdue "breakout" candidate.
    #     COLOR GAMES ONLY — neutral for Pula Puti, same as Gap Analysis.
    if not is_two_color_game:
        breakout_scores = {}
        for c in candidates:
            last_seen = next((i for i in range(len(wide_majorities) - 1, -1, -1) if wide_majorities[i] == c), None)
            gap_since = wide_n if last_seen is None else (wide_n - 1 - last_seen)
            typical_gap = gap_due[c][1] if c in gap_due else (wide_n / max(1, wide_majorities.count(c)))
            breakout_scores[c] = (gap_since / typical_gap) if typical_gap else 0
        max_breakout = max(breakout_scores.values()) if breakout_scores else 0
        for c in candidates:
            technique_scores[c]["breakout_prediction"] = min(breakout_scores[c] / max_breakout, 1.0) if max_breakout > 0 else 0.5
        if max_breakout > 1.5:
            breakout_color = max(breakout_scores, key=lambda c: breakout_scores[c])
            fired_techniques.append(f"Breakout Prediction: {COLOR_LABELS.get(breakout_color, breakout_color)} is overdue ({breakout_scores[breakout_color]:.1f}x its typical gap)")
    else:
        for c in candidates:
            technique_scores[c]["breakout_prediction"] = 0.5  # neutral — contributes nothing either way

    intelligent_picker_total = {
        c: sum(technique_scores[c].values()) / len(technique_scores[c])
        for c in candidates
    } if candidates else {}
    intelligent_picker_color = max(intelligent_picker_total, key=lambda c: intelligent_picker_total[c]) if intelligent_picker_total else None
    intelligent_picker = {
        "color": intelligent_picker_color,
        "confidence_pct": round(intelligent_picker_total.get(intelligent_picker_color, 0) * 100, 1) if intelligent_picker_color else 0,
        "techniques_fired": fired_techniques,
        "technique_breakdown": {t: round(technique_scores[intelligent_picker_color][t], 2) for t in technique_scores[intelligent_picker_color]} if intelligent_picker_color else {},
        "technique_count": 8 if is_two_color_game else 10,
    }

    # ------------------------------------------------------------------
    # UNIFIED PICKING — GAME-SPECIFIC, per request:
    #   - Pula Puti: ALL 3 slots now use ONE single engine — the Pula Puti
    #     Pattern Play strategy signals (Reverse Martingale/Paroli, Color
    #     Streak Tracking, Pattern Spotting 3-1 Rule, Randomizer Injection;
    #     no Hot/Cold, no Overdue). There is no longer a separate "Top-8
    #     Techniques" pass for slots 1-2 in Pula Puti — one engine drives
    #     all 3 picks, one card in the UI.
    #   - Color Games: UNCHANGED — still the Top-8 Color Pattern
    #     Techniques engine for all 3 slots, exactly as before. This
    #     branch was not touched.
    # ------------------------------------------------------------------
    if is_two_color_game:
        pula_puti_scores = {c: 0.0 for c in color_ids}
        pula_puti_reasons = []

        if streak_count >= 3:
            for c in color_ids:
                if c != streak_color:
                    pula_puti_scores[c] += 1.0
            pula_puti_reasons.append(f"Color Streak Tracking: {COLOR_LABELS.get(streak_color, streak_color)} streak of {streak_count} — favoring reversal")
        elif streak_count >= 1:
            for c in color_ids:
                if c == streak_color:
                    pula_puti_scores[c] += 0.8
            pula_puti_reasons.append(f"Reverse Martingale (Paroli): riding {COLOR_LABELS.get(streak_color, streak_color)}'s short {streak_count}-round streak — triple possible if it continues")

        if len(recent_majorities) >= 3 and len(set(recent_majorities[-3:])) == 1:
            cluster_c = recent_majorities[-1]
            for c in color_ids:
                if c != cluster_c:
                    pula_puti_scores[c] += 1.0
            pula_puti_reasons.append(f"Pattern Spotting (3-1 Rule): {COLOR_LABELS.get(cluster_c, cluster_c)} hit 3x — betting opposite")

        for c in color_ids:
            wildcard = (hash((uid, n, c)) % 1000) / 1000.0 * 0.3
            pula_puti_scores[c] += wildcard
        pula_puti_reasons.append("Randomizer Injection: small wildcard weight applied to avoid pure predictability")

        # AUTOMATIC BOOST — Combo Pattern Match: scans the ENTIRE saved
        # Pula Puti history for every past round whose exact 3-color combo
        # (order-independent, over this game's own R/W/GO universe)
        # matches the CURRENT latest round, then tallies which colors most
        # often followed those exact matches. Applies to ALL 3 picks here
        # (Pula Puti is fully unified — no reserved streak slot). Runs on
        # every request automatically; influence scales with how many
        # real historical matches were found, capping out around 15+
        # matches so a thin sample can't dominate the unified engine.
        current_combo = tuple(sorted(latest))
        combo_follow_counts = {c: 0 for c in color_ids}
        combo_matches = 0
        for i in range(1, n):
            past_combo = tuple(sorted(history[i - 1]["dice"]))
            if past_combo == current_combo:
                combo_matches += 1
                for c in set(history[i]["dice"]):
                    combo_follow_counts[c] += 1
        combo_boosted_colors = []
        if combo_matches > 0:
            confidence_scale = min(combo_matches / 15.0, 1.0)
            for c in color_ids:
                if combo_follow_counts[c] == 0:
                    continue
                follow_rate = combo_follow_counts[c] / combo_matches
                boost = follow_rate * confidence_scale * 0.9
                if boost > 0.02:
                    pula_puti_scores[c] += boost
                    combo_boosted_colors.append((c, combo_follow_counts[c], combo_matches))
        combo_boosted_colors.sort(key=lambda x: x[1], reverse=True)
        if combo_boosted_colors:
            top_combo = combo_boosted_colors[0]
            pula_puti_reasons.append(
                f"Combo Pattern Match: found {combo_matches} past round(s) with this exact 3-color combo — {COLOR_LABELS.get(top_combo[0], top_combo[0])} followed {top_combo[1]}/{combo_matches}x"
            )

        REPEAT_DECAY = 0.55  # a repeat pick must still "earn" its spot against decayed competition — allows genuine triples
        working_scores = dict(pula_puti_scores)
        picks = []
        for _ in range(3):
            best = max(working_scores, key=lambda c: working_scores[c])
            picks.append(best)
            working_scores[best] *= REPEAT_DECAY

        ranked_intelligent = sorted(color_ids, key=lambda c: pula_puti_scores.get(c, 0), reverse=True)
        intelligent_picker_total = pula_puti_scores  # used below for separation metric
        intelligent_picker_color = picks[0]
        intelligent_picker = {
            "color": intelligent_picker_color,
            "confidence_pct": round(max(pula_puti_scores.values(), default=0) * 40, 1),
            "techniques_fired": pula_puti_reasons,
            "technique_breakdown": {},
            "technique_count": 4,
            "engine": "pula_puti_unified",
        }
        already_picked = set(picks)
        slot3_pick = picks[2]
        slot3_reasons = []  # no separate slot-3 card for Pula Puti — one unified engine/card now
    else:
        # Color Games reserves slot 1 for Win Streak and ranks complete
        # sets using the adaptive model and the seven enabled techniques.
        base_scores = {c: float(scores.get(c, 0.0)) for c in color_ids}

        # COLOR GAMES ONLY — 7 Color Pattern Techniques added back on top
        # of the adaptive model, per request: Last-Result Tracking,
        # Hot vs. Cold, Mirror Pattern, Odd-Even Distribution, Alternating
        # Rhythm, Gap Analysis, Weighted Probability. Deliberately NOT
        # included: Cluster Break, Cycle Mapping, Breakout Prediction.
        # (technique_scores for all 10 are still computed by the shared
        # block above; only these 7 keys are read here.) Their average is
        # added straight onto each color's adaptive score.
        CG_ENABLED_TECHNIQUES = (
            "last_result", "hot_cold", "mirror", "odd_even",
            "alternating_rhythm", "gap_analysis", "weighted_probability",
        )
        CG_ENABLED_LABELS = (
            "Last-Result Tracking", "Hot vs. Cold", "Mirror Pattern",
            "Odd-Even Distribution", "Alternating Rhythm", "Gap Analysis",
            "Weighted Probability",
        )
        for c in color_ids:
            enabled_vals = [technique_scores[c][t] for t in CG_ENABLED_TECHNIQUES if t in technique_scores.get(c, {})]
            if enabled_vals:
                base_scores[c] += sum(enabled_vals) / len(enabled_vals)
        cg_fired_techniques = [f for f in fired_techniques if f.startswith(CG_ENABLED_LABELS)]

        # Bound the costly walk-forward replay on Python Workers.
        if USE_D1:
            # Full walk-forward evaluation exceeds the free Python Worker CPU
            # budget even with 80 rounds. Rank three distinct colors using
            # the already-computed adaptive scores; keep measured exact
            # performance unavailable rather than inventing statistics.
            ranked = sorted(color_ids, key=lambda c: (-base_scores[c], c))
            combination_sets = [ranked[:3]]
            for offset in range(1, 3):
                alternate = [ranked[offset % len(ranked)], ranked[(offset + 2) % len(ranked)], ranked[(offset + 4) % len(ranked)]]
                if alternate not in combination_sets:
                    combination_sets.append(alternate)
            exact_metrics = None
        else:
            combination_sets, exact_metrics = rank_color_combinations(history, color_ids)
        picks = combination_sets[0]
        intelligent_picker_total = base_scores
        ranked_intelligent = sorted(color_ids, key=base_scores.__getitem__, reverse=True)
        intelligent_picker = None

    top_score = intelligent_picker_total.get(ranked_intelligent[0], 0) if ranked_intelligent else 0
    low_score = intelligent_picker_total.get(ranked_intelligent[-1], 0) if ranked_intelligent else 0
    separation = max(0.0, top_score - low_score)
    evaluated = sum(attempts.values())
    learned_hit_rate = (sum(hits.values()) / evaluated) if evaluated else 0.0
    confidence = round(min(94.0, 48 + min(n, 60) * 0.35 + separation * 22 + learned_hit_rate * 10))
    maturity_label = "Supreme" if n >= 100 else "Advanced" if n >= 40 else "Learning" if n >= 10 else "Bootstrap"

    logger.info(
        "[SMART PICK] user=%s rounds=%s maturity=%s unified_picks=%s",
        uid, n, maturity_label, picks,
    )
    gemini_pick, gemini_status, gemini_provider_status = (None, "not_applicable", "not_applicable")
    if not is_two_color_game:
        gemini_pick, gemini_status, gemini_provider_status = generate_gemini_color_pick(
            uid, history, tuple(color_ids), include_diagnostics=True)
    return ok({
        "picks": picks,
        **({} if is_two_color_game else {"combination_sets": combination_sets, "exact_metrics": exact_metrics, "gemini_pick": gemini_pick, "gemini_status": gemini_status, "gemini_provider_status": gemini_provider_status}),
        "streak_color": streak_color,
        "streak_count": streak_count,
        "sources": ["intelligent", "intelligent", "intelligent"],
        "confidence": confidence,
        "model_stage": maturity_label,
        "rounds_learned": n,
        "evaluated_picks": evaluated,
        "color_scores": {color: round(scores[color] * 100, 2) for color in color_ids},
        "signals": ["color_movement", "position_transition", "recent_momentum", "absence_gap", "historical_pick_accuracy"],
        "storage": "cloudflare_d1" if USE_D1 else "postgresql" if USE_DATABASE else "local",
        "daily_master": daily_master,
        "auto_optimized": n >= BACKTEST_MIN_ROUNDS and not USE_D1,
        "optimized_strategy": best_preset_name,
        "pattern_boosters": boosted_colors,
        "intelligent_picker": intelligent_picker,
        # UNIFIED for Color Games too, per request: picks 2 & 3 no longer
        # get a separate "3rd Ball" card — the single Intelligent Picker
        # card above now covers both, matching how Pula Puti was already
        # unified. slot3_strategy is never populated anymore (kept as a
        # field for backward compatibility, always null).
        "slot3_strategy": None,
        "_debug_game_mode": {"game_name_received": game_name_param, "is_two_color_game": is_two_color_game, "color_ids": list(color_ids)},
    })


@app.route("/api/color-games/reconcile-prediction-stats", methods=["POST"])
def color_results_reconcile_stats():
    """
    Repair endpoint: recomputes Match Count / Result Status for every
    persisted row that has an AI Pick recorded but a missing/incorrect
    evaluation (e.g. rows saved before server-side evaluation existed).
    Safe to re-run any time — never touches rows with no prediction to
    evaluate against.
    """
    result = color_games.reconcile_prediction_stats(result_sheet=request.args.get("result_sheet"))
    return ok(result)


@app.route("/api/color-games/results/<record_id>", methods=["PUT"])
def color_results_update(record_id):
    data = request.get_json(force=True) or {}
    if not isinstance(data, dict):
        return fail("Expected a JSON object.", 400)
    if any(f"Dice {index}" in data for index in range(1, 4)):
        updated = color_games.correct_color_game_dice(
            record_id, [data.get(f"Dice {index}") for index in range(1, 4)],
            user_id=gs.current_user_id(),
        )
    else:
        updated = color_games.update_color_game_result(record_id, data, result_sheet=data.get("Result Sheet"))
    if not updated:
        return fail(f"Record {record_id} not found.", 404)
    return ok({"record_id": record_id, "updated": True})


@app.route("/api/color-games/results/<record_id>", methods=["DELETE"])
def color_results_delete(record_id):
    result_sheet = request.args.get("result_sheet")
    deleted = color_games.delete_color_game_result(record_id, result_sheet=result_sheet, soft_delete=True)
    if not deleted:
        return fail(f"Record {record_id} not found.", 404)

    # PostgreSQL-only deletion. Refresh internal analytics without making
    # any external Google Sheets request.
    google_sync = {"attempted": False, "disabled": True, "reason": "PostgreSQL-only mode"}

    try:
        mem.process_new_color_game_results()
        mem.evaluate_pending_predictions()
    except Exception as exc:
        logger.warning("Memory refresh after Color Game deletion failed: %s", exc)

    return ok({"record_id": record_id, "status": "Deleted", "google_sync": google_sync})


@app.route("/api/color-games/predictions", methods=["GET"])
def predictions_get():
    return ok(color_games.get_predictions(
        platform=request.args.get("platform"),
        game_name=request.args.get("game_name"),
        result_status=request.args.get("result_status"),
    ))


@app.route("/api/color-games/predictions", methods=["POST"])
def predictions_post():
    data = request.get_json(force=True) or {}
    record = color_games.save_prediction(data)
    return ok(record)


@app.route("/api/color-games/predictions/<prediction_id>", methods=["PUT"])
def predictions_update(prediction_id):
    data = request.get_json(force=True) or {}
    updated = color_games.update_prediction(prediction_id, data)
    if not updated:
        return fail(f"Prediction {prediction_id} not found.", 404)
    return ok({"prediction_id": prediction_id, "updated": True})


# --------------------------------------------------------------------------
# Legacy import
# --------------------------------------------------------------------------

@app.route("/api/legacy/import", methods=["POST"])
def legacy_import():
    if "file" not in request.files:
        return fail("No file uploaded. Attach it as multipart field 'file'.", 400)
    f = request.files["file"]
    filename = secure_filename(f.filename or "legacy_upload")
    dest = UPLOAD_DIR / filename
    f.save(dest)

    migrate_forward = request.form.get("migrate_forward", "false").lower() == "true"
    summary = legacy.import_legacy_excel(str(dest), migrate_forward=migrate_forward)

    if migrate_forward:
        uid = gs.current_user_id()
        try:
            summary["pipeline"] = result_pipeline.process_legacy_result(uid, migrate_forward=migrate_forward)
        except Exception as exc:
            logger.warning("Legacy import pipeline follow-up (memory/Google sync) failed: %s", exc)
            summary["pipeline"] = {"error": str(exc)}

    return ok(summary)


@app.route("/api/legacy/errors", methods=["GET"])
def legacy_errors():
    from storage import excel_manager as em
    rows = em.read_rows(em.LEGACY_FILE, "Import Errors", legacy.IMPORT_ERROR_HEADERS)
    return ok(rows)


@app.route("/api/legacy/migrations", methods=["GET"])
def legacy_migrations():
    from storage import excel_manager as em
    rows = em.read_rows(em.LEGACY_FILE, "Migration Logs", legacy.MIGRATION_LOG_HEADERS)
    return ok(rows)


# --------------------------------------------------------------------------
# Backups
# --------------------------------------------------------------------------

@app.route("/api/backups", methods=["GET"])
def backups_list():
    return ok(backups.list_backups())


@app.route("/api/backups", methods=["POST"])
def backups_create():
    data = request.get_json(silent=True) or {}
    target_name = data.get("workbook")  # "lotto_results" | "color_games_results" | "legacy_results" | None (=all)
    target_path = backups.WORKBOOKS.get(target_name) if target_name else None
    created = backups.create_excel_backup(target_path)
    return ok({"created": created})


@app.route("/api/backups/restore", methods=["POST"])
def backups_restore():
    data = request.get_json(force=True) or {}
    filename = data.get("filename")
    confirm = bool(data.get("confirm"))
    if not filename:
        return fail("filename is required.", 400)
    restored_path = backups.restore_backup(filename, confirm=confirm)
    return ok({"restored": restored_path})


# --------------------------------------------------------------------------
# Downloads / export
# --------------------------------------------------------------------------

_DOWNLOADABLE = {
    "lotto": lambda: __import__("storage.excel_manager", fromlist=["LOTTO_FILE"]).LOTTO_FILE,
    "color_games": lambda: __import__("storage.excel_manager", fromlist=["COLOR_GAMES_FILE"]).COLOR_GAMES_FILE,
    "legacy": lambda: __import__("storage.excel_manager", fromlist=["LEGACY_FILE"]).LEGACY_FILE,
}


@app.route("/api/download/<workbook>", methods=["GET"])
def download_workbook(workbook):
    from storage import excel_manager as em
    mapping = {
        "lotto": em.LOTTO_FILE,
        "color_games": em.COLOR_GAMES_FILE,
        "legacy": em.LEGACY_FILE,
    }
    path = mapping.get(workbook)
    if not path or not Path(path).exists():
        return fail(f"Unknown or missing workbook '{workbook}'.", 404)
    return send_file(path, as_attachment=True, download_name=Path(path).name)


@app.route("/api/export", methods=["POST"])
def export_filtered():
    """
    Export a filtered result set (Lotto or Color Games) to a brand-new
    .xlsx (or .csv) file in storage/exports/ and return it for download.
    Body: { "type": "lotto"|"color_games", "format": "xlsx"|"csv", ...filters }
    """
    import csv as csv_mod
    from datetime import datetime
    from openpyxl import Workbook
    from storage.excel_manager import STORAGE_DIR

    data = request.get_json(force=True) or {}
    export_type = data.get("type", "lotto")
    fmt = data.get("format", "xlsx")

    if export_type == "lotto":
        rows = lotto.get_lotto_results(
            game_name=data.get("game_name"), start_date=data.get("start_date"), end_date=data.get("end_date")
        )
        headers = lotto.LOTTO_HEADERS
    else:
        rows = color_games.get_color_game_results(
            platform=data.get("platform"),
            game_name=data.get("game_name"),
            start_date=data.get("start_date"),
            end_date=data.get("end_date"),
            result_sheet=data.get("result_sheet"),
        )
        headers = color_games.RESULT_HEADERS

    export_dir = STORAGE_DIR / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    filename = f"{export_type}_export_{ts}.{fmt}"
    out_path = export_dir / filename

    if fmt == "csv":
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            writer = csv_mod.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "Export"
        ws.append(headers)
        for row in rows:
            ws.append([row.get(h, "") for h in headers])
        wb.save(out_path)

    return send_file(out_path, as_attachment=True, download_name=filename)


# --------------------------------------------------------------------------
# AI Memory & Pattern Intelligence
# --------------------------------------------------------------------------

@app.route("/api/memory/init", methods=["POST"])
def memory_init():
    return ok(mem.initialize_memory_container())


@app.route("/api/memory/sync", methods=["POST"])
def memory_sync():
    return ok(mem.sync_excel_results_to_memory())


@app.route("/api/memory/overview", methods=["GET"])
def memory_overview():
    from memory.database import get_connection, MEMORY_DB
    with get_connection() as conn:
        lotto_count = conn.execute("SELECT COUNT(*) c FROM lotto_result_memory").fetchone()["c"]
        color_count = conn.execute("SELECT COUNT(*) c FROM color_game_result_memory").fetchone()["c"]
        pred_total = conn.execute("SELECT COUNT(*) c FROM prediction_memory").fetchone()["c"]
        pred_pending = conn.execute("SELECT COUNT(*) c FROM prediction_memory WHERE result_status='Pending'").fetchone()["c"]
        best = conn.execute(
            "SELECT strategy_name, performance_score FROM strategy_performance ORDER BY performance_score DESC LIMIT 3"
        ).fetchall()
        worst = conn.execute(
            "SELECT strategy_name, performance_score FROM strategy_performance WHERE total_predictions > 0 ORDER BY performance_score ASC LIMIT 3"
        ).fetchall()
        last_sync = conn.execute("SELECT MAX(last_synced_at) t FROM sync_checkpoints").fetchone()["t"]
        quality_flags = conn.execute(
            "SELECT COUNT(*) c FROM learning_events WHERE event_type='data_quality_flag'"
        ).fetchone()["c"]
    model = mem.get_active_model_version()
    return ok({
        "total_lotto_records": lotto_count,
        "total_color_game_records": color_count,
        "total_predictions_evaluated": pred_total - pred_pending,
        "pending_predictions": pred_pending,
        "best_strategies": [dict(r) for r in best],
        "weakest_strategies": [dict(r) for r in worst],
        "last_memory_update": last_sync,
        "current_model_version": model,
        "database_size_bytes": MEMORY_DB.stat().st_size if MEMORY_DB.exists() else 0,
        "data_quality_warnings": quality_flags,
        "disclaimer": mem.DISCLAIMER,
    })


@app.route("/api/memory/lotto/patterns/<game_name>", methods=["GET"])
def memory_lotto_patterns(game_name):
    return ok(mem.analyze_lotto_patterns(game_name))


@app.route("/api/memory/lotto/rebuild/<game_name>", methods=["POST"])
def memory_lotto_rebuild(game_name):
    return ok(mem.rebuild_lotto_statistics(game_name))


@app.route("/api/memory/color-games/patterns", methods=["GET"])
def memory_color_patterns():
    platform = request.args.get("platform")
    game_name = request.args.get("game_name")
    if not platform or not game_name:
        return fail("platform and game_name are required.", 400)
    return ok(mem.analyze_color_game_patterns(platform, game_name))


@app.route("/api/memory/color-games/rebuild", methods=["POST"])
def memory_color_rebuild():
    data = request.get_json(force=True) or {}
    return ok(mem.rebuild_color_game_statistics(data.get("platform"), data.get("game_name")))


@app.route("/api/memory/intelligent-pick/lotto", methods=["POST"])
def memory_pick_lotto():
    data = request.get_json(force=True) or {}
    try:
        picks = mem.generate_lotto_intelligent_pick(
            game_name=data["game_name"],
            pick_count=int(data.get("pick_count", 1)),
            mode=data.get("mode", "balanced"),
            excluded_strategies=data.get("excluded_strategies"),
        )
        uid = gs.current_user_id()
        pick_list = picks if isinstance(picks, list) else [picks]
        for p in pick_list:
            try:
                result_pipeline.process_intelligent_pick(uid, p)
            except Exception as exc:
                logger.warning("Intelligent Pick Google sync follow-up failed: %s", exc)
        return ok(picks)
    except RuntimeError as exc:
        return fail(str(exc), 422)


@app.route("/api/memory/intelligent-pick/color-game", methods=["POST"])
def memory_pick_color():
    data = request.get_json(force=True) or {}
    try:
        pick = mem.generate_color_game_intelligent_pick(
            platform=data["platform"], game_name=data["game_name"], mode=data.get("mode", "balanced"),
            excluded_strategies=data.get("excluded_strategies"),
        )
        uid = gs.current_user_id()
        try:
            result_pipeline.process_intelligent_pick(uid, pick)
        except Exception as exc:
            logger.warning("Intelligent Pick Google sync follow-up failed: %s", exc)
        return ok(pick)
    except RuntimeError as exc:
        return fail(str(exc), 422)


@app.route("/api/memory/predictions", methods=["GET"])
def memory_predictions():
    from memory.database import get_connection
    prediction_type = request.args.get("type")
    status = request.args.get("status")
    query = "SELECT * FROM prediction_memory WHERE 1=1"
    params = []
    if prediction_type:
        query += " AND prediction_type = ?"; params.append(prediction_type)
    if status:
        query += " AND result_status = ?"; params.append(status)
    query += " ORDER BY generated_at DESC LIMIT 500"
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(query, params).fetchall()]
    return ok(rows)


@app.route("/api/memory/evaluate", methods=["POST"])
def memory_evaluate():
    return ok(mem.evaluate_pending_predictions())


@app.route("/api/memory/predictions/<prediction_id>/cancel", methods=["POST"])
def memory_cancel_prediction(prediction_id):
    data = request.get_json(silent=True) or {}
    cancelled = mem.cancel_prediction(prediction_id, reason=data.get("reason", ""))
    if not cancelled:
        return fail("Prediction not found or not Pending.", 404)
    return ok({"prediction_id": prediction_id, "status": "Cancelled"})


@app.route("/api/memory/strategy-performance", methods=["GET"])
def memory_strategy_performance():
    from memory.database import get_connection
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM strategy_performance ORDER BY performance_score DESC"
        ).fetchall()]
    return ok(rows)


@app.route("/api/memory/learning-logs", methods=["GET"])
def memory_learning_logs():
    from memory.database import get_connection
    with get_connection() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM learning_events ORDER BY created_at DESC LIMIT 300"
        ).fetchall()]
    return ok(rows)


@app.route("/api/memory/model-versions", methods=["GET"])
def memory_model_versions():
    return ok(mem.list_model_versions())


@app.route("/api/memory/model-versions", methods=["POST"])
def memory_register_model_version():
    data = request.get_json(force=True) or {}
    version_id = mem.register_model_version(
        engine_name=data.get("engine_name", "SupraLotto-IntelligentPick"),
        version=data.get("version", "1.0"),
        training_data_start=data.get("training_data_start"),
        training_data_end=data.get("training_data_end"),
        records_analyzed=int(data.get("records_analyzed", 0)),
        notes=data.get("notes", ""),
    )
    return ok({"model_version_id": version_id})


@app.route("/api/memory/backups", methods=["GET"])
def memory_backups_list():
    return ok(mem.list_memory_backups())


@app.route("/api/memory/backups", methods=["POST"])
def memory_backups_create():
    return ok({"created": mem.create_memory_backup(), "snapshot": mem.create_memory_snapshot()})


@app.route("/api/memory/backups/restore", methods=["POST"])
def memory_backups_restore():
    data = request.get_json(force=True) or {}
    restored = mem.restore_memory_backup(data.get("filename"), confirm=bool(data.get("confirm")))
    return ok({"restored": restored})


@app.route("/api/memory/rebuild", methods=["POST"])
def memory_rebuild_route():
    return ok(mem.rebuild_memory())


@app.route("/api/memory/validate", methods=["GET"])
def memory_validate():
    return ok(mem.validate_memory_integrity())


@app.route("/api/memory/data-quality", methods=["GET"])
def memory_data_quality():
    from memory.database import get_connection
    with get_connection() as conn:
        lotto_flagged = [dict(r) for r in conn.execute(
            "SELECT * FROM lotto_result_memory WHERE data_quality_score < 80 ORDER BY imported_at DESC LIMIT 200"
        ).fetchall()]
        color_flagged = [dict(r) for r in conn.execute(
            "SELECT * FROM color_game_result_memory WHERE data_quality_score < 80 ORDER BY imported_at DESC LIMIT 200"
        ).fetchall()]
    return ok({"lotto_low_quality": lotto_flagged, "color_game_low_quality": color_flagged})


# --------------------------------------------------------------------------
# Storage settings (Local Excel Only / Google Sheets Only / Hybrid)
# Identity always comes from the server-side session — never trust a
# user_id sent by the frontend.
# --------------------------------------------------------------------------

@app.route("/api/storage/settings", methods=["GET"])
def storage_settings_get():
    import time as _time
    _t0 = _time.perf_counter()
    uid = gs.current_user_id()
    settings = gs.get_storage_settings(uid)
    _t_settings = _time.perf_counter()
    account = gs.get_connected_google_account(uid)
    sheet = gs.get_user_spreadsheet(uid, "single")
    _t_account = _time.perf_counter()
    # BUG FIX: the frontend's Storage/Data card (renderDataStorageCard) reads
    # `pending_count` straight off this endpoint's response — but this route
    # never included it (only /api/sync/status did), so it silently always
    # rendered as 0 no matter how many items were actually queued. Merge the
    # real counts in here too so both endpoints agree.
    counts = gs.queue_status_counts(uid)
    total_ms = (_time.perf_counter() - _t0) * 1000
    logger.info("[PROFILE STORAGE TIMING] storage_settings_ms=%.1f google_status_ms=%.1f total_ms=%.1f cache_hit=false",
                (_t_settings - _t0) * 1000, (_t_account - _t_settings) * 1000, total_ms)
    return ok({
        "storage_mode": settings.get("storage_mode", "hybrid"),
        "spreadsheet_mode": settings.get("spreadsheet_mode", "one_spreadsheet"),
        "sync_direction": settings.get("sync_direction", "two_way"),
        "google_account": account,
        "spreadsheet": sheet,
        "last_sync_at": settings.get("last_sync_at"),
        "pending_count": counts["pending"] + counts["processing"],
        "failed_count": counts["dead_letter"],
    })


@app.route("/api/storage/settings", methods=["POST"])
def storage_settings_set():
    """
    Normal users never see a storage-mode picker — the app is always
    "Hybrid" for them (per spec). Only an admin request (X-Admin-Key) may
    change storage_mode/spreadsheet_mode/sync_direction; a non-admin request
    that tries to change storage_mode is rejected outright rather than
    silently ignored, so the frontend can surface a clear error if it's ever
    called from somewhere it shouldn't be. automatic_sync/offline_fallback
    remain changeable by anyone (those aren't part of the "advanced" surface
    being hidden — they're just background-behavior toggles).
    """
    uid = gs.current_user_id()
    data = request.get_json(force=True) or {}
    admin_only_fields = {"storage_mode", "spreadsheet_mode", "sync_direction"}
    if any(k in data for k in admin_only_fields) and not _is_admin_request():
        return fail("Storage mode is managed automatically (Hybrid) and can only be changed in Advanced/Admin mode.", 403)
    mode = data.get("storage_mode")
    if mode and mode not in ("local_excel", "google_sheets", "hybrid"):
        return fail("storage_mode must be one of: local_excel, google_sheets, hybrid", 400)
    fields = {k: v for k, v in data.items() if k in (
        "storage_mode", "spreadsheet_mode", "sync_direction", "automatic_sync", "offline_fallback"
    )}
    return ok(gs.update_storage_settings(uid, **fields))


# --------------------------------------------------------------------------
# Permanent user profile — the SAME session user_id (gs.current_user_id())
# used everywhere else (Google connections, spreadsheets, Color Games
# history, stats) is the single canonical identity here too. This endpoint
# and the username-update endpoint are the ONLY things that may touch the
# `users` table's identity fields, and a GET here must NEVER create a new
# username or public_user_id for an existing row — only db.get_or_create_user
# does that, and only the very first time a session's row doesn't exist yet.
# --------------------------------------------------------------------------

@app.route("/api/profile", methods=["GET"])
def get_profile():
    uid = gs.current_user_id()
    logger.info("[USER SESSION] Session user ID: %s", uid)
    user = gs.get_or_create_user(uid)
    logger.info("[USER PROFILE] Public user ID: %s", user.get("public_user_id"))
    logger.info("[USER PROFILE] Username: %s", user.get("username"))
    return ok({
        "user_id": user.get("public_user_id"),
        "username": user.get("username"),
        "created_at": user.get("created_at"),
    })


@app.route("/api/profile/username", methods=["PATCH"])
def patch_profile_username():
    uid = gs.current_user_id()
    logger.info("[USER SESSION] Session user ID: %s", uid)
    data = request.get_json(silent=True) or {}
    new_username = (data.get("username") or "").strip()
    try:
        user = gs.update_username(uid, new_username)
        return ok({
            "user_id": user.get("public_user_id"),
            "username": user.get("username"),
        })
    except ValueError as exc:
        return fail(str(exc), 400)


# --------------------------------------------------------------------------
# Google OAuth — ONE platform-level client (owner-configured in .env).
# End users only ever click Connect/Reconnect/Disconnect; they never see
# or touch Google Cloud Console, .env, or any developer setup.
# --------------------------------------------------------------------------

@app.route("/api/google/status", methods=["GET"])
def google_status():
    import time as _time
    _t0 = _time.perf_counter()
    from google_sheets.settings_store_paths import APP_DB
    logger.info("[GOOGLE STATUS] Request received")
    uid = gs.current_user_id()
    logger.info("[GOOGLE STATUS] Session user ID: %s", uid)
    logger.info("[GOOGLE STATUS] Database path: %s", APP_DB)

    account = gs.get_connected_google_account(uid)
    logger.info("[GOOGLE STATUS] Connection row found: %s", bool(account.get("connected")))
    logger.info("[GOOGLE STATUS] Connection status: %s", account.get("connection_status"))

    # Merge the persisted spreadsheet mapping in too — a prior bug class was
    # the status endpoint only ever checking google_connections (OAuth
    # tokens) and never looking at user_spreadsheets, so a token-valid user
    # with a saved spreadsheet could still get an incomplete response. Do
    # this even if the user has no spreadsheet yet (spreadsheet_id: None is
    # fine — that's a different, legitimate state from "not connected").
    spreadsheet = gs.get_user_spreadsheet(uid, "single")
    account["spreadsheet_id"] = spreadsheet.get("spreadsheet_id") if spreadsheet else None
    account["spreadsheet_name"] = spreadsheet.get("spreadsheet_name") if spreadsheet else None
    account["spreadsheet_url"] = spreadsheet.get("spreadsheet_url") if spreadsheet else None
    settings = gs.get_storage_settings(uid)
    account["storage_mode"] = settings.get("storage_mode")
    account["last_sync_at"] = settings.get("last_sync_at")
    queue_counts = gs.queue_status_counts(uid)
    account["pending_sync"] = queue_counts.get("pending", 0) + queue_counts.get("processing", 0)

    # verification_status distinguishes "we found a saved connection" from
    # "we live-verified it with Google" — we never live-verify here (that
    # would make the whole card depend on Google's API being up), so this
    # is always "ok" when a row exists. Only a genuinely missing/disconnected
    # row, or an explicit disconnect, should ever produce connected:false.
    account["verification_status"] = "ok" if account.get("connected") else "not_connected"
    account["account_email"] = account.get("google_email")  # exact field name the frontend/spec expects

    logger.info("[GOOGLE STATUS] Spreadsheet ID: %s", account.get("spreadsheet_id"))
    logger.info("[GOOGLE STATUS] Response connected: %s", account.get("connected"))
    total_ms = (_time.perf_counter() - _t0) * 1000
    logger.info("[PROFILE STORAGE TIMING] storage_settings_ms=0.0 google_status_ms=%.1f total_ms=%.1f cache_hit=false", total_ms, total_ms)
    return ok(account)


@app.route("/auth/google/connect", methods=["GET"])
def auth_google_connect():
    uid = gs.current_user_id()  # establishes/reuses the session BEFORE redirecting to Google
    try:
        auth_url = gs.start_google_oauth(uid)
    except gs.GoogleOwnerConfigMissingError as exc:
        return fail(str(exc), 503)
    return redirect(auth_url)


# Back-compat alias for the earlier /auth/google route name.
@app.route("/auth/google", methods=["GET"])
def auth_google_legacy_alias():
    return auth_google_connect()


def _frontend_url() -> str:
    # Where the static frontend (Cloudflare Pages) is deployed. The OAuth
    # popup is opened FROM the frontend but Google redirects back to THIS
    # backend (the registered redirect URI) — so after finishing the
    # handshake we redirect the browser back to the frontend to close itself.
    return os.environ.get("FRONTEND_URL", "http://127.0.0.1:8788").rstrip("/")


@app.route("/auth/google/callback", methods=["GET"])
def auth_google_callback():
    # Structured, secret-safe logging only: never the authorization code,
    # access token, refresh token, client secret, or full cookie/session
    # contents. oauth_manager already logs state/verifier PRESENCE (not
    # values) and the exception TYPE (not message) on failure — this route
    # just decides what to show the user.
    state = request.args.get("state", "")
    try:
        result = gs.handle_google_oauth_callback(request.url, state)
        email = result.get("google_email") or ""
        return redirect(f"{_frontend_url()}/oauth-complete.html?status=success&email={email}")
    except gs.OAuthAlreadyCompletedError as exc:
        # This exact callback URL was already processed once and the user
        # IS connected — a neutral "already_connected" status, not an error
        # banner, so oauth-complete.html/the frontend don't scare the user
        # over something that isn't actually a failure.
        return redirect(f"{_frontend_url()}/oauth-complete.html?status=already_connected&message={exc}")
    except gs.OAuthStateError as exc:
        # Missing/expired/replayed state or PKCE verifier — safe, user-facing message.
        return redirect(f"{_frontend_url()}/oauth-complete.html?status=error&message={exc}")
    except gs.GoogleNotConnectedError as exc:
        return redirect(f"{_frontend_url()}/oauth-complete.html?status=error&message={exc}")
    except gs.GoogleOwnerConfigMissingError as exc:
        return redirect(f"{_frontend_url()}/oauth-complete.html?status=error&message={exc}")
    except Exception as exc:
        logger.error("oauth_callback_failed error_type=unhandled exception_type=%s", type(exc).__name__)
        return redirect(f"{_frontend_url()}/oauth-complete.html?status=error&message=Something%20went%20wrong.%20Please%20try%20again.")


@app.route("/api/google/reconnect", methods=["POST"])
def google_reconnect():
    # Reconnect is just Connect again with prompt=consent, which start_google_oauth already sets —
    # the frontend opens /auth/google/connect the same way. This endpoint exists for symmetry with
    # the spec and to explicitly clear any stale error state first.
    uid = gs.current_user_id()
    from google_sheets import db as gsdb
    gsdb.mark_connection_error(uid, "", status="not_connected")
    try:
        auth_url = gs.start_google_oauth(uid)
    except gs.GoogleOwnerConfigMissingError as exc:
        return fail(str(exc), 503)
    return ok({"authorization_url": auth_url})


@app.route("/api/google/disconnect", methods=["POST"])
def google_disconnect():
    uid = gs.current_user_id()
    logger.info("[GOOGLE DISCONNECT] User ID: %s", uid)
    result = gs.disconnect_google_account(uid)
    logger.info("[GOOGLE DISCONNECT] Connection removed by explicit request")
    return ok(result)


# --------------------------------------------------------------------------
# Personal spreadsheet setup — ADMIN/ADVANCED ONLY. Normal users never call
# these: spreadsheet creation/reconnection/repair now happens automatically
# right after Google Connect (see oauth_manager.handle_google_oauth_callback
# -> spreadsheet_manager.ensure_user_spreadsheet()) and self-heals on the
# sync path if the spreadsheet is later deleted from Drive. These routes
# remain for the Advanced Settings panel — manually switching spreadsheets,
# importing an existing one, etc.
# --------------------------------------------------------------------------

@app.route("/api/google/spreadsheets/create", methods=["POST"])
@require_admin
def google_spreadsheet_create():
    uid = gs.current_user_id()
    logger.info("[GOOGLE CONNECT] User ID: %s", uid)
    data = request.get_json(silent=True) or {}
    title = data.get("title") or gs.__dict__.get("DEFAULT_SPREADSHEET_TITLE", "SupraLotto Personal Data")
    try:
        result = gs.create_user_spreadsheet(uid, title=title)
        logger.info("[GOOGLE CONNECT] Spreadsheet ID: %s", result.get("spreadsheet_id"))
        logger.info("[GOOGLE CONNECT] Connection saved")
        return ok(result)
    except gs.GoogleNotConnectedError as exc:
        return fail(str(exc), 401)
    except Exception as exc:
        logger.error("[GOOGLE CONNECT] ERROR creating spreadsheet for user_id=%s: %s", uid, exc)
        return fail(f"Could not create spreadsheet: {exc}", 500)


@app.route("/api/google/spreadsheets/connect-existing", methods=["POST"])
@require_admin
def google_spreadsheet_connect_existing():
    uid = gs.current_user_id()
    logger.info("[GOOGLE CONNECT] User ID: %s", uid)
    data = request.get_json(force=True) or {}
    url = data.get("url", "")
    confirm = bool(data.get("create_missing_worksheets"))
    try:
        result = gs.connect_existing_spreadsheet(uid, url, create_missing=confirm)
        if result.get("needs_confirmation"):
            return ok(result)
        logger.info("[GOOGLE CONNECT] Spreadsheet ID: %s", result.get("spreadsheet_id"))
        logger.info("[GOOGLE CONNECT] Connection saved")
        return ok(result)
    except gs.GoogleNotConnectedError as exc:
        return fail(str(exc), 401)
    except Exception as exc:
        logger.error("[GOOGLE CONNECT] ERROR connecting existing spreadsheet for user_id=%s: %s", uid, exc)
        return fail(str(exc), 400)


@app.route("/api/google/spreadsheets/list", methods=["GET"])
def google_spreadsheets_list():
    return ok(gs.list_user_spreadsheets(gs.current_user_id()))


@app.route("/api/google/spreadsheets/status", methods=["GET"])
def google_spreadsheets_status():
    sheet = gs.get_user_spreadsheet(gs.current_user_id(), "single")
    return ok(sheet or {"connected": False})


@app.route("/api/google/spreadsheets/validate", methods=["POST"])
@require_admin
def google_spreadsheets_validate():
    uid = gs.current_user_id()
    try:
        return ok(gs.validate_spreadsheet_connection(uid))
    except gs.GoogleNotConnectedError as exc:
        return fail(str(exc), 401)


@app.route("/api/google/spreadsheets/disconnect", methods=["POST"])
@require_admin
def google_spreadsheets_disconnect():
    return ok(gs.disconnect_spreadsheet(gs.current_user_id()))


# --------------------------------------------------------------------------
# Migration
# --------------------------------------------------------------------------

@app.route("/api/migration/excel-to-google", methods=["POST"])
def migration_excel_to_google():
    uid = gs.current_user_id()
    try:
        return ok(gs.migrate_excel_to_google(uid))
    except Exception as exc:
        return fail(str(exc), 400)


# --------------------------------------------------------------------------
# Google Sheets -> PostgreSQL migration audit — admin-only. Verifies (and,
# with migrate=true, imports) every supported worksheet's historical rows
# into PostgreSQL for one connected user (?user_id=...) or every connected
# user at once (no user_id given). See backend/db/migration_audit.py for
# the full engine — this route is a thin, admin-gated wrapper around it.
#
# Query params:
#   dry_run=true   -> read-only, zero DB writes (default posture unless
#                      migrate=true is also explicitly passed)
#   migrate=true    -> insert missing PostgreSQL rows (still per-worksheet
#                       safe-transaction; never updates/deletes)
#   user_id=<id>    -> audit a single user instead of every connected user
# --------------------------------------------------------------------------

@app.route("/api/admin/google-migration/audit", methods=["POST"])
@require_admin
def admin_google_migration_audit():
    if not USE_DATABASE:
        return fail("This audit requires PostgreSQL (DATABASE_URL) to be configured — nothing to compare against on Excel-only storage.", 400)

    dry_run_param = (request.args.get("dry_run", "") or "").strip().lower()
    migrate_param = (request.args.get("migrate", "") or "").strip().lower()
    migrate = migrate_param in ("1", "true", "yes")
    # dry_run defaults to True unless migrate=true was explicitly passed —
    # matches the spec: migration only ever happens when explicitly asked.
    dry_run = (dry_run_param in ("1", "true", "yes")) or not migrate

    single_user_id = (request.args.get("user_id") or "").strip() or None

    from db.migration_audit import run_migration_audit, run_migration_audit_all_users

    try:
        if single_user_id:
            report = run_migration_audit(single_user_id, dry_run=dry_run, migrate=migrate)
        else:
            report = run_migration_audit_all_users(dry_run=dry_run, migrate=migrate)
        return ok(report)
    except Exception as exc:
        logger.error("[GOOGLE MIGRATION AUDIT] request failed: %s", exc)
        return fail(f"Migration audit failed: {exc}", 500)


# --------------------------------------------------------------------------
# Automatic Sync status + control — powers the "Automatic Sync" status card
# (Active / Last automatic sync / Pending / Failed / Google Sheets /
# Memory Container) so normal users never need to click Sync Now for
# ordinary game-result processing. "Force Sync Now" and "Retry Failed
# Sync" call into the SAME queue processor as the automatic background
# tick — nothing here is a separate code path.
# --------------------------------------------------------------------------

@app.route("/api/sync/status", methods=["GET"])
def sync_status():
    uid = gs.current_user_id()
    settings = gs.get_storage_settings(uid)
    counts = gs.queue_status_counts(uid)
    account = gs.get_connected_google_account(uid)
    sheet = gs.get_user_spreadsheet(uid, "single")

    storage_mode = settings.get("storage_mode", "hybrid")
    google_connected = bool(account and account.get("connected"))
    spreadsheet_connected = bool(sheet and sheet.get("spreadsheet_id"))
    pending = counts["pending"] + counts["processing"]
    failed = counts["dead_letter"]

    # Indicator color, per spec: green = fully synced, yellow = pending,
    # red = sync attention required (failed items or reconnect needed),
    # gray = Local Device Only mode (Google sync intentionally not in use).
    if storage_mode == "local_excel":
        indicator = "gray"
    elif failed > 0 or (account and account.get("connection_status") not in (None, "connected")):
        indicator = "red"
    elif pending > 0:
        indicator = "yellow"
    else:
        indicator = "green"

    return ok({
        "automatic_sync_enabled": bool(settings.get("automatic_sync", 1)),
        "storage_mode": storage_mode,
        "indicator": indicator,
        "last_automatic_sync_at": settings.get("last_sync_at"),
        "pending_count": pending,
        "failed_count": failed,
        "google_sheets_connected": google_connected,
        "spreadsheet_connected": spreadsheet_connected,
        "memory_container_updated_at": settings.get("last_sync_at"),
    })


@app.route("/api/sync/force", methods=["POST"])
def sync_force():
    """
    'Force Sync Now' — secondary/troubleshooting action for normal users
    (automatic sync already runs on every save + on the triggers listed in
    the frontend). Processes every due queue item for this user right now
    instead of waiting for the next opportunistic tick or retry window.
    """
    uid = gs.current_user_id()
    result = result_pipeline.process_due_sync_queue(user_id=uid)
    gs_db_update = {}
    try:
        from google_sheets import db as gsdb
        gsdb.update_storage_settings(uid, last_sync_at=result_pipeline._now())
    except Exception:
        pass
    return ok(result)


@app.route("/api/sync/retry-failed", methods=["POST"])
def sync_retry_failed():
    """'Retry Failed Sync' — only shown in the UI when failed_count > 0. Moves dead_letter items back to pending, then processes immediately."""
    uid = gs.current_user_id()
    requeued = gs.requeue_dead_letter_items(uid)
    result = result_pipeline.process_due_sync_queue(user_id=uid)
    return ok({"requeued": requeued, **result})


@app.route("/api/google/sync/status", methods=["GET"])
def google_sync_status():
    """Status specifically for the 'Color Games History' Google Sheets sync (distinct from /api/sync/status, which covers all destinations)."""
    uid = gs.current_user_id()
    return ok(result_pipeline.get_google_sync_status(uid))


@app.route("/api/google/sync/color-games", methods=["POST"])
def google_sync_color_games_backfill():
    """
    Backfill: appends every local Color Games record not yet present in the
    connected spreadsheet's 'Color Games History' worksheet. Safe to call
    repeatedly (duplicate-checked on Record ID). Returns
    {total_records, synced, skipped, failed, errors}.
    """
    uid = gs.current_user_id()
    result = result_pipeline.backfill_color_games_history(uid)
    return ok(result)


@app.route("/api/admin/background-jobs/retry", methods=["POST"])
@require_admin
def admin_background_jobs_retry():
    """
    Manual admin retry for the full background pipeline (Section 3 of the
    save-flow performance spec) — google_sheets_sync, memory_ingestion,
    prediction_evaluation, pattern_update, strategy_statistics_update,
    excel_export. Unlike /api/sync/force (which only replays the durable
    google_sheets/color_game_history QUEUE), this re-runs the entire
    _background_color_game_stages() pipeline for a user's most recent Color
    Game results — for recovery after a stuck/failed background pass (e.g.
    after a Render free-tier sleep interrupted the original background
    thread). Body: {"user_id": "...", "limit": 20} — user_id required,
    limit optional (default 20, max 100).
    """
    body = request.get_json(silent=True) or {}
    target_user_id = str(body.get("user_id") or "").strip()
    if not target_user_id:
        return fail("user_id is required", 400)
    limit = min(max(int(body.get("limit") or 20), 1), 100)

    from services import result_pipeline as rp
    if os.environ.get("DATABASE_URL", "").strip() or USE_D1:
        from db import services as color_games
    else:
        from storage import color_games_excel_storage as color_games

    try:
        rows = color_games.get_color_game_results(user_id=target_user_id, include_deleted=False)
    except Exception as exc:
        logger.error("[ADMIN BACKGROUND RETRY] Could not load records for user %s: %s", target_user_id, exc)
        return fail("Could not load records for that user", 500)

    rows = sorted(rows, key=lambda r: str(r.get("Date Saved", "")), reverse=True)[:limit]
    requeued = 0
    for row in rows:
        try:
            rp._run_in_background(rp._background_color_game_stages, target_user_id, row, None)
            requeued += 1
        except Exception as exc:
            logger.error("[ADMIN BACKGROUND RETRY] Failed to requeue record %s: %s", row.get("Record ID", ""), exc)

    logger.info("[ADMIN BACKGROUND RETRY] user_id=%s requeued=%d of %d recent records", target_user_id, requeued, len(rows))
    return ok({"requeued": requeued, "checked": len(rows)})


if __name__ == "__main__":
    # Core initialization + stuck-item recovery already ran at module import
    # time above (so gunicorn/production gets it too) — this block just
    # adds one immediate queue pass for local `python app.py` runs, instead
    # of waiting up to a minute for the first opportunistic before_request tick.
    if not POSTGRES_ONLY_MODE:
        try:
            result_pipeline.process_due_sync_queue()
        except Exception as exc:
            logger.warning("Startup sync queue pass failed (will retry via the opportunistic tick): %s", exc)

    port = int(os.environ.get("PORT", 5000))
    logger.info("SupraLotto Excel backend starting on http://127.0.0.1:%s", port)
    app.run(host="127.0.0.1", port=port, debug=True)
