"""
db_sqlite.py

SQLite implementation of the Google integration persistence API — this is
the ORIGINAL db.py content, unchanged, kept as the local-dev fallback (no
DATABASE_URL set) and as the read source for the one-time migration into
Postgres (see backend/db/sqlite_google_migration.py). db.py itself is now a
thin dispatcher between this module and backend/db/google_repository.py
(the Postgres implementation) — see db.py's docstring.

storage/oauth/app.db (SQLite, local, gitignored). Every row is keyed by
user_id so one user's Google connection/spreadsheets can never be read or
modified through another user's session — see session_manager.py for how
user_id is derived (always from the server-side session, never from a
frontend-supplied value).

Access tokens and refresh tokens are stored ENCRYPTED (crypto.py) — this
module never writes plaintext tokens to disk.
"""

from __future__ import annotations

import logging
import random
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator, Optional

from .settings_store_paths import APP_DB
from . import crypto

logger = logging.getLogger("supralotto.user_identity")

DDL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    public_user_id TEXT,
    username TEXT,
    email TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS google_connections (
    connection_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE REFERENCES users(user_id),
    google_account_id TEXT,
    google_email TEXT,
    google_display_name TEXT,
    google_profile_picture TEXT,
    encrypted_access_token TEXT,
    encrypted_refresh_token TEXT,
    token_expiry TEXT,
    granted_scopes TEXT,
    connection_status TEXT NOT NULL DEFAULT 'not_connected',
    connected_at TEXT,
    last_refreshed_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_storage_settings (
    settings_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL UNIQUE REFERENCES users(user_id),
    storage_mode TEXT NOT NULL DEFAULT 'hybrid',
    spreadsheet_mode TEXT NOT NULL DEFAULT 'one_spreadsheet',
    single_spreadsheet_id TEXT,
    lotto_spreadsheet_id TEXT,
    color_games_spreadsheet_id TEXT,
    legacy_spreadsheet_id TEXT,
    sync_direction TEXT NOT NULL DEFAULT 'two_way',
    automatic_sync INTEGER NOT NULL DEFAULT 1,
    offline_fallback INTEGER NOT NULL DEFAULT 1,
    last_sync_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_queue (
    queue_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    record_type TEXT NOT NULL,       -- lotto | color_game | prediction | intelligent_pick | legacy
    operation TEXT NOT NULL DEFAULT 'upsert',
    payload_json TEXT NOT NULL,
    destination TEXT NOT NULL DEFAULT 'google_sheets',
    status TEXT NOT NULL DEFAULT 'pending',   -- pending | processing | completed | failed | dead_letter
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_retry_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE(user_id, record_id, record_type, destination)
);
CREATE INDEX IF NOT EXISTS idx_sync_queue_due ON sync_queue(status, next_retry_at);

CREATE TABLE IF NOT EXISTS user_spreadsheets (
    record_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    spreadsheet_type TEXT NOT NULL,      -- single | lotto | color_games | legacy
    spreadsheet_id TEXT NOT NULL,
    spreadsheet_name TEXT,
    spreadsheet_url TEXT,
    owner_email TEXT,
    connection_status TEXT NOT NULL DEFAULT 'connected',
    created_by_app INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_validated_at TEXT,
    last_synced_at TEXT,
    UNIQUE(user_id, spreadsheet_type)
);
"""


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(APP_DB), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize_db() -> None:
    with get_connection() as conn:
        conn.executescript(DDL)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "public_user_id" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN public_user_id TEXT")
        try:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_public_user_id ON users(public_user_id)")
        except sqlite3.IntegrityError:
            pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


_USERNAME_ADJ = ["Swift", "Smart", "Lucky", "Sharp", "Bold", "Quick", "Bright", "Keen"]
_USERNAME_NOUN = ["Player", "Gamer", "Master", "Hunter", "Seeker", "Chaser", "Picker", "Winner"]


def _generate_default_username() -> str:
    return f"{random.choice(_USERNAME_ADJ)}{random.choice(_USERNAME_NOUN)}{random.randint(0, 99)}"


def _generate_public_user_id() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
    return "".join(random.choice(alphabet) for _ in range(9))


def get_or_create_user(user_id: str, username: Optional[str] = None) -> dict[str, Any]:
    initialize_db()
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if row:
            row = dict(row)
            if not row.get("public_user_id"):
                new_public_id = _generate_public_user_id()
                conn.execute("UPDATE users SET public_user_id = ?, updated_at = ? WHERE user_id = ?",
                             (new_public_id, _now(), user_id))
                row["public_user_id"] = new_public_id
            logger.info("[USER PROFILE] Existing user loaded")
            logger.info("[USER PROFILE] Internal ID: %s", user_id)
            logger.info("[USER PROFILE] Public user ID: %s", row.get("public_user_id"))
            logger.info("[USER PROFILE] Username: %s", row.get("username"))
            return row

        now = _now()
        public_id = _generate_public_user_id()
        final_username = username or _generate_default_username()
        conn.execute(
            "INSERT INTO users (user_id, public_user_id, username, created_at, updated_at, status) "
            "VALUES (?,?,?,?,?, 'active')",
            (user_id, public_id, final_username, now, now),
        )
        conn.execute(
            """INSERT OR IGNORE INTO user_storage_settings
               (settings_id, user_id, created_at, updated_at) VALUES (?,?,?,?)""",
            (str(uuid.uuid4()), user_id, now, now),
        )
        row = dict(conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone())
        logger.info("[USER CREATE] New persistent user created")
        logger.info("[USER CREATE] Internal ID: %s", user_id)
        logger.info("[USER CREATE] Public user ID: %s", public_id)
        logger.info("[USER CREATE] Username: %s", final_username)
        return row


_USERNAME_RE = re.compile(r"^[a-zA-Z0-9]{6,12}$")


def update_username(user_id: str, new_username: str) -> dict[str, Any]:
    new_username = (new_username or "").strip()
    if not _USERNAME_RE.match(new_username):
        raise ValueError("Username must be 6-12 alphanumeric characters.")
    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not existing:
            raise ValueError("No profile found for this session.")
        conn.execute(
            "UPDATE users SET username = ?, updated_at = ? WHERE user_id = ?",
            (new_username, _now(), user_id),
        )
        row = dict(conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone())
    logger.info("[USER UPDATE] Username changed")
    logger.info("[USER UPDATE] User ID unchanged: %s", user_id)
    if row.get("public_user_id") != existing["public_user_id"]:
        logger.error("[USER INTEGRITY ERROR] Unexpected user ID regeneration for user_id=%s", user_id)
    return row


def user_exists(user_id: str) -> bool:
    with get_connection() as conn:
        row = conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return bool(row)


def save_google_connection(
    user_id: str,
    access_token: Optional[str],
    refresh_token: Optional[str],
    token_expiry: Optional[str],
    granted_scopes: list[str],
    google_account_id: Optional[str] = None,
    google_email: Optional[str] = None,
    google_display_name: Optional[str] = None,
    google_profile_picture: Optional[str] = None,
) -> None:
    initialize_db()
    now = _now()
    with get_connection() as conn:
        existing = conn.execute("SELECT connection_id, encrypted_refresh_token FROM google_connections WHERE user_id = ?", (user_id,)).fetchone()
        enc_refresh = crypto.encrypt(refresh_token) if refresh_token else (existing["encrypted_refresh_token"] if existing else None)
        conn.execute(
            """INSERT INTO google_connections
               (connection_id, user_id, google_account_id, google_email, google_display_name,
                google_profile_picture, encrypted_access_token, encrypted_refresh_token,
                token_expiry, granted_scopes, connection_status, connected_at, last_refreshed_at,
                last_error, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?, 'connected', ?, ?, NULL, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 google_account_id=COALESCE(excluded.google_account_id, google_connections.google_account_id),
                 google_email=COALESCE(excluded.google_email, google_connections.google_email),
                 google_display_name=COALESCE(excluded.google_display_name, google_connections.google_display_name),
                 google_profile_picture=COALESCE(excluded.google_profile_picture, google_connections.google_profile_picture),
                 encrypted_access_token=excluded.encrypted_access_token,
                 encrypted_refresh_token=excluded.encrypted_refresh_token,
                 token_expiry=excluded.token_expiry, granted_scopes=excluded.granted_scopes,
                 connection_status='connected', last_refreshed_at=excluded.last_refreshed_at,
                 last_error=NULL, updated_at=excluded.updated_at""",
            (str(uuid.uuid4()), user_id, google_account_id, google_email, google_display_name,
             google_profile_picture, crypto.encrypt(access_token), enc_refresh, token_expiry,
             ",".join(granted_scopes), now, now, now, now),
        )


def get_google_connection(user_id: str) -> Optional[dict[str, Any]]:
    initialize_db()
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM google_connections WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def list_all_google_connections(only_status: Optional[str] = "connected") -> list[dict[str, Any]]:
    """All google_connections rows — used by the migration audit tool to
    iterate every connected user rather than requiring a specific user_id.
    only_status='connected' (default) restricts to currently-connected
    accounts; pass None to include every row regardless of status."""
    initialize_db()
    with get_connection() as conn:
        if only_status:
            rows = conn.execute(
                "SELECT * FROM google_connections WHERE connection_status = ? ORDER BY connected_at DESC",
                (only_status,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM google_connections ORDER BY connected_at DESC").fetchall()
    return [dict(r) for r in rows]


def get_decrypted_tokens(user_id: str) -> Optional[dict[str, Any]]:
    conn_row = get_google_connection(user_id)
    if not conn_row:
        return None
    return {
        "access_token": crypto.decrypt(conn_row.get("encrypted_access_token")),
        "refresh_token": crypto.decrypt(conn_row.get("encrypted_refresh_token")),
        "scopes": (conn_row.get("granted_scopes") or "").split(",") if conn_row.get("granted_scopes") else [],
    }


def mark_connection_error(user_id: str, error: str, status: str = "reconnect_required") -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE google_connections SET connection_status = ?, last_error = ?, updated_at = ? WHERE user_id = ?",
            (status, error, _now(), user_id),
        )


def disconnect_google_connection(user_id: str) -> None:
    with get_connection() as conn:
        conn.execute(
            """UPDATE google_connections SET
                 encrypted_access_token = NULL, encrypted_refresh_token = NULL,
                 connection_status = 'not_connected', updated_at = ?
               WHERE user_id = ?""",
            (_now(), user_id),
        )
        conn.execute(
            "UPDATE user_spreadsheets SET connection_status = 'owner_disconnected' WHERE user_id = ?",
            (user_id,),
        )
        conn.execute("DELETE FROM sync_queue WHERE user_id = ?", (user_id,))


def get_storage_settings(user_id: str) -> dict[str, Any]:
    get_or_create_user(user_id)
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM user_storage_settings WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else {}


def update_storage_settings(user_id: str, **fields: Any) -> dict[str, Any]:
    get_or_create_user(user_id)
    allowed = {
        "storage_mode", "spreadsheet_mode", "single_spreadsheet_id", "lotto_spreadsheet_id",
        "color_games_spreadsheet_id", "legacy_spreadsheet_id", "sync_direction",
        "automatic_sync", "offline_fallback", "last_sync_at",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_storage_settings(user_id)
    updates["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    with get_connection() as conn:
        conn.execute(f"UPDATE user_storage_settings SET {set_clause} WHERE user_id = ?", (*updates.values(), user_id))
    return get_storage_settings(user_id)


def save_user_spreadsheet(
    user_id: str, spreadsheet_type: str, spreadsheet_id: str, spreadsheet_name: str,
    spreadsheet_url: str, owner_email: Optional[str] = None,
) -> dict[str, Any]:
    now = _now()
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO user_spreadsheets
               (record_id, user_id, spreadsheet_type, spreadsheet_id, spreadsheet_name, spreadsheet_url,
                owner_email, connection_status, created_by_app, created_at, last_validated_at)
               VALUES (?,?,?,?,?,?,?, 'connected', 1, ?, ?)
               ON CONFLICT(user_id, spreadsheet_type) DO UPDATE SET
                 spreadsheet_id=excluded.spreadsheet_id, spreadsheet_name=excluded.spreadsheet_name,
                 spreadsheet_url=excluded.spreadsheet_url, owner_email=excluded.owner_email,
                 connection_status='connected', last_validated_at=excluded.last_validated_at""",
            (str(uuid.uuid4()), user_id, spreadsheet_type, spreadsheet_id, spreadsheet_name,
             spreadsheet_url, owner_email, now, now),
        )
    return get_user_spreadsheet(user_id, spreadsheet_type)


def get_user_spreadsheet(user_id: str, spreadsheet_type: str = "single") -> Optional[dict[str, Any]]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM user_spreadsheets WHERE user_id = ? AND spreadsheet_type = ?",
            (user_id, spreadsheet_type),
        ).fetchone()
    return dict(row) if row else None


def list_user_spreadsheets(user_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM user_spreadsheets WHERE user_id = ?", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def disconnect_user_spreadsheet(user_id: str, spreadsheet_type: str = "single") -> bool:
    with get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM user_spreadsheets WHERE user_id = ? AND spreadsheet_type = ?",
            (user_id, spreadsheet_type),
        )
        return cur.rowcount > 0


def touch_spreadsheet_synced(user_id: str, spreadsheet_type: str = "single") -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE user_spreadsheets SET last_synced_at = ? WHERE user_id = ? AND spreadsheet_type = ?",
            (_now(), user_id, spreadsheet_type),
        )


def mark_spreadsheet_validated(user_id: str, connection_status: str, spreadsheet_type: str = "single") -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE user_spreadsheets SET last_validated_at = ?, connection_status = ? WHERE user_id = ? AND spreadsheet_type = ?",
            (_now(), connection_status, user_id, spreadsheet_type),
        )


import json as _json

RETRY_SCHEDULE_SECONDS = [60, 300, 900, 3600, 21600]


def enqueue_sync_item(
    user_id: str, record_id: str, record_type: str, payload: dict[str, Any],
    operation: str = "upsert", destination: str = "google_sheets",
) -> dict[str, Any]:
    initialize_db()
    now = _now()
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO sync_queue
               (queue_id, user_id, record_id, record_type, operation, payload_json,
                destination, status, attempt_count, next_retry_at, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?, 'pending', 0, ?, ?, ?)
               ON CONFLICT(user_id, record_id, record_type, destination) DO UPDATE SET
                 payload_json = excluded.payload_json,
                 operation = excluded.operation,
                 status = CASE WHEN sync_queue.status = 'completed' THEN 'completed' ELSE 'pending' END,
                 next_retry_at = CASE WHEN sync_queue.status = 'completed' THEN sync_queue.next_retry_at ELSE excluded.next_retry_at END,
                 updated_at = excluded.updated_at""",
            (str(uuid.uuid4()), user_id, record_id, record_type, operation, _json.dumps(payload),
             destination, now, now, now),
        )
        row = conn.execute(
            "SELECT * FROM sync_queue WHERE user_id=? AND record_id=? AND record_type=? AND destination=?",
            (user_id, record_id, record_type, destination),
        ).fetchone()
    return dict(row) if row else {}


def get_due_queue_items(user_id: Optional[str] = None, limit: int = 25) -> list[dict[str, Any]]:
    initialize_db()
    now = _now()
    with get_connection() as conn:
        if user_id:
            rows = conn.execute(
                """SELECT * FROM sync_queue WHERE user_id = ? AND status = 'pending' AND next_retry_at <= ?
                   ORDER BY created_at ASC LIMIT ?""",
                (user_id, now, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM sync_queue WHERE status = 'pending' AND next_retry_at <= ?
                   ORDER BY created_at ASC LIMIT ?""",
                (now, limit),
            ).fetchall()
    return [dict(r) for r in rows]


def mark_queue_item_processing(queue_id: str) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE sync_queue SET status = 'processing', updated_at = ? WHERE queue_id = ?",
            (_now(), queue_id),
        )


def mark_queue_item_completed(queue_id: str) -> None:
    now = _now()
    with get_connection() as conn:
        conn.execute(
            "UPDATE sync_queue SET status = 'completed', updated_at = ?, completed_at = ? WHERE queue_id = ?",
            (now, now, queue_id),
        )


def mark_queue_item_failed(queue_id: str, error: str) -> str:
    with get_connection() as conn:
        row = conn.execute("SELECT attempt_count FROM sync_queue WHERE queue_id = ?", (queue_id,)).fetchone()
        attempt = (row["attempt_count"] if row else 0) + 1
        if attempt > len(RETRY_SCHEDULE_SECONDS):
            conn.execute(
                """UPDATE sync_queue SET status='dead_letter', attempt_count=?, last_error=?, updated_at=?
                   WHERE queue_id=?""",
                (attempt, error[:500], _now(), queue_id),
            )
            return "dead_letter"
        delay = RETRY_SCHEDULE_SECONDS[attempt - 1]
        next_retry = (datetime.now().timestamp()) + delay
        next_retry_str = datetime.fromtimestamp(next_retry).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """UPDATE sync_queue SET status='pending', attempt_count=?, last_error=?, next_retry_at=?, updated_at=?
               WHERE queue_id=?""",
            (attempt, error[:500], next_retry_str, _now(), queue_id),
        )
        return "pending"


def recover_stuck_processing_items(older_than_seconds: int = 600) -> int:
    initialize_db()
    cutoff = datetime.fromtimestamp(datetime.now().timestamp() - older_than_seconds).strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        cur = conn.execute(
            "UPDATE sync_queue SET status='pending', updated_at=? WHERE status='processing' AND updated_at < ?",
            (_now(), cutoff),
        )
        return cur.rowcount


def queue_status_counts(user_id: str) -> dict[str, int]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) c FROM sync_queue WHERE user_id = ? GROUP BY status", (user_id,)
        ).fetchall()
    counts = {"pending": 0, "processing": 0, "completed": 0, "failed": 0, "dead_letter": 0}
    for r in rows:
        counts[r["status"]] = r["c"]
    return counts


def list_failed_queue_items(user_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM sync_queue WHERE user_id = ? AND status = 'dead_letter' ORDER BY updated_at DESC",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def requeue_dead_letter_items(user_id: str) -> int:
    now = _now()
    with get_connection() as conn:
        cur = conn.execute(
            """UPDATE sync_queue SET status='pending', attempt_count=0, last_error=NULL,
                 next_retry_at=?, updated_at=? WHERE user_id=? AND status='dead_letter'""",
            (now, now, user_id),
        )
        return cur.rowcount
