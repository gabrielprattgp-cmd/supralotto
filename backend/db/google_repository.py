"""
backend/db/google_repository.py

Postgres (or local SQLite-via-SQLAlchemy) implementation of the EXACT same
function names/signatures/return shapes as
backend/google_sheets/db_sqlite.py — this is what google_sheets/db.py
dispatches to when DATABASE_URL is set. oauth_manager.py, session_manager.py,
spreadsheet_manager.py, color_games_sheets_storage.py, lotto_sheets_storage.py,
and app.py all call `google_sheets.db.<function>` (or `gs.<wrapper>`) and
never know or care which backend actually answered — the OAuth flow, PKCE,
and every call site are completely unchanged.

Crypto (token encryption) is imported lazily inside functions rather than
at module load time, purely to avoid any import-order fragility between the
google_sheets and db packages (each can import the other's submodules
without either package's __init__.py needing to have finished first).

Return values are plain dicts with the SAME keys the SQLite row objects
produced (dict(sqlite3.Row) in db_sqlite.py) — callers do row.get("field"),
never row.field, so this drop-in works without any caller changes.
"""

from __future__ import annotations

import json
import logging
import random
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import select, func as sa_func

from . import models as m
from .session import get_session

logger = logging.getLogger("supralotto.user_identity")

_USERNAME_ADJ = ["Swift", "Smart", "Lucky", "Sharp", "Bold", "Quick", "Bright", "Keen"]
_USERNAME_NOUN = ["Player", "Gamer", "Master", "Hunter", "Seeker", "Chaser", "Picker", "Winner"]
_USERNAME_RE = re.compile(r"^[a-zA-Z0-9]{6,12}$")
RETRY_SCHEDULE_SECONDS = [60, 300, 900, 3600, 21600]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _generate_default_username() -> str:
    return f"{random.choice(_USERNAME_ADJ)}{random.choice(_USERNAME_NOUN)}{random.randint(0, 99)}"


def _generate_public_user_id() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
    return "".join(random.choice(alphabet) for _ in range(9))


def _user_dict(u: m.User) -> dict[str, Any]:
    return {
        "user_id": u.user_id, "public_user_id": u.public_user_id, "username": u.username,
        "email": u.email, "status": u.status,
        "created_at": str(u.created_at) if u.created_at else _now(),
        "updated_at": str(u.updated_at) if u.updated_at else _now(),
    }


def initialize_db() -> None:
    """No-op for Postgres — table creation is Alembic's job (see
    backend/alembic/versions/). app.py already calls Base.metadata.create_all()
    as a convenience fallback for environments that haven't run migrations
    yet, so this function existing (and being a safe no-op) preserves every
    call site in db_sqlite-derived code that calls initialize_db()."""
    return None


# --------------------------------------------------------------------------
# users
# --------------------------------------------------------------------------

def get_or_create_user(user_id: str, username: Optional[str] = None) -> dict[str, Any]:
    with get_session() as session:
        row = session.execute(select(m.User).where(m.User.user_id == user_id)).scalar_one_or_none()
        if row:
            if not row.public_user_id:
                row.public_user_id = _generate_public_user_id()
                row.updated_at = datetime.utcnow()
                session.commit()
            logger.info("[USER PROFILE] Existing user loaded")
            logger.info("[USER PROFILE] Internal ID: %s", user_id)
            logger.info("[USER PROFILE] Public user ID: %s", row.public_user_id)
            logger.info("[USER PROFILE] Username: %s", row.username)
            return _user_dict(row)

        public_id = _generate_public_user_id()
        final_username = username or _generate_default_username()
        row = m.User(user_id=user_id, public_user_id=public_id, username=final_username, status="active")
        session.add(row)
        session.flush()
        # Storage settings row created alongside, same as db_sqlite.py's
        # get_or_create_user (INSERT OR IGNORE into user_storage_settings).
        existing_settings = session.execute(
            select(m.StorageSettings).where(m.StorageSettings.user_id == user_id)
        ).scalar_one_or_none()
        if not existing_settings:
            session.add(m.StorageSettings(user_id=user_id))
        session.commit()
        logger.info("[USER CREATE] New persistent user created")
        logger.info("[USER CREATE] Internal ID: %s", user_id)
        logger.info("[USER CREATE] Public user ID: %s", public_id)
        logger.info("[USER CREATE] Username: %s", final_username)
        return _user_dict(row)


def update_username(user_id: str, new_username: str) -> dict[str, Any]:
    new_username = (new_username or "").strip()
    if not _USERNAME_RE.match(new_username):
        raise ValueError("Username must be 6-12 alphanumeric characters.")
    with get_session() as session:
        row = session.execute(select(m.User).where(m.User.user_id == user_id)).scalar_one_or_none()
        if not row:
            raise ValueError("No profile found for this session.")
        prev_public_id = row.public_user_id
        row.username = new_username
        row.updated_at = datetime.utcnow()
        session.commit()
        logger.info("[USER UPDATE] Username changed")
        logger.info("[USER UPDATE] User ID unchanged: %s", user_id)
        if row.public_user_id != prev_public_id:
            logger.error("[USER INTEGRITY ERROR] Unexpected user ID regeneration for user_id=%s", user_id)
        return _user_dict(row)


def user_exists(user_id: str) -> bool:
    with get_session() as session:
        return session.execute(select(m.User.id).where(m.User.user_id == user_id)).first() is not None


# --------------------------------------------------------------------------
# google_connections
# --------------------------------------------------------------------------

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
    from google_sheets import crypto  # lazy import — see module docstring
    now = _now()
    with get_session() as session:
        row = session.execute(
            select(m.GoogleConnection).where(m.GoogleConnection.user_id == user_id)
        ).scalar_one_or_none()
        enc_access = crypto.encrypt(access_token)
        enc_refresh = crypto.encrypt(refresh_token) if refresh_token else (row.encrypted_refresh_token if row else None)

        if row:
            row.google_account_id = google_account_id or row.google_account_id
            row.google_email = google_email or row.google_email
            row.google_display_name = google_display_name or row.google_display_name
            row.google_profile_picture = google_profile_picture or row.google_profile_picture
            row.encrypted_access_token = enc_access
            row.encrypted_refresh_token = enc_refresh
            row.token_expiry = token_expiry
            row.granted_scopes = ",".join(granted_scopes)
            row.connection_status = "connected"
            row.last_refreshed_at = now
            row.last_error = None
            row.updated_at = datetime.utcnow()
        else:
            row = m.GoogleConnection(
                user_id=user_id, google_account_id=google_account_id, google_email=google_email,
                google_display_name=google_display_name, google_profile_picture=google_profile_picture,
                encrypted_access_token=enc_access, encrypted_refresh_token=enc_refresh,
                token_expiry=token_expiry, granted_scopes=",".join(granted_scopes),
                connection_status="connected", connected_at=now, last_refreshed_at=now,
            )
            session.add(row)
        session.commit()
        logger.info("[GOOGLE TOKEN][DB] Connection saved for user_id=%s (Postgres)", user_id)


def _connection_dict(row: m.GoogleConnection) -> dict[str, Any]:
    return {
        "connection_id": row.connection_id, "user_id": row.user_id,
        "google_account_id": row.google_account_id, "google_email": row.google_email,
        "google_display_name": row.google_display_name, "google_profile_picture": row.google_profile_picture,
        "encrypted_access_token": row.encrypted_access_token, "encrypted_refresh_token": row.encrypted_refresh_token,
        "token_expiry": row.token_expiry, "granted_scopes": row.granted_scopes,
        "connection_status": row.connection_status, "connected_at": row.connected_at,
        "last_refreshed_at": row.last_refreshed_at, "last_error": row.last_error,
    }


def get_google_connection(user_id: str) -> Optional[dict[str, Any]]:
    with get_session() as session:
        row = session.execute(
            select(m.GoogleConnection).where(m.GoogleConnection.user_id == user_id)
        ).scalar_one_or_none()
        return _connection_dict(row) if row else None


def list_all_google_connections(only_status: Optional[str] = "connected") -> list[dict[str, Any]]:
    """All google_connections rows — used by the migration audit tool to
    iterate every connected user rather than requiring a specific user_id.
    only_status='connected' (default) restricts to currently-connected
    accounts; pass None to include every row regardless of status."""
    with get_session() as session:
        stmt = select(m.GoogleConnection)
        if only_status:
            stmt = stmt.where(m.GoogleConnection.connection_status == only_status)
        stmt = stmt.order_by(m.GoogleConnection.connected_at.desc())
        rows = session.execute(stmt).scalars().all()
        return [_connection_dict(r) for r in rows]


def get_decrypted_tokens(user_id: str) -> Optional[dict[str, Any]]:
    from google_sheets import crypto  # lazy import — see module docstring
    conn_row = get_google_connection(user_id)
    if not conn_row:
        return None
    return {
        "access_token": crypto.decrypt(conn_row.get("encrypted_access_token")),
        "refresh_token": crypto.decrypt(conn_row.get("encrypted_refresh_token")),
        "scopes": (conn_row.get("granted_scopes") or "").split(",") if conn_row.get("granted_scopes") else [],
    }


def mark_connection_error(user_id: str, error: str, status: str = "reconnect_required") -> None:
    with get_session() as session:
        row = session.execute(
            select(m.GoogleConnection).where(m.GoogleConnection.user_id == user_id)
        ).scalar_one_or_none()
        if row:
            row.connection_status = status
            row.last_error = error
            row.updated_at = datetime.utcnow()
            session.commit()


def disconnect_google_connection(user_id: str) -> None:
    """Wipes tokens (never the row itself), releases the spreadsheet link,
    and clears the sync queue — mirrors db_sqlite.py exactly, and per the
    latest spec: Disconnect must ONLY remove Google authorization, never
    Color Games/Lotto/Memory/stats/predictions (untouched here — those live
    in entirely separate tables)."""
    with get_session() as session:
        conn_row = session.execute(
            select(m.GoogleConnection).where(m.GoogleConnection.user_id == user_id)
        ).scalar_one_or_none()
        if conn_row:
            conn_row.encrypted_access_token = None
            conn_row.encrypted_refresh_token = None
            conn_row.connection_status = "not_connected"
            conn_row.updated_at = datetime.utcnow()
        sheets = session.execute(
            select(m.GoogleSpreadsheet).where(m.GoogleSpreadsheet.user_id == user_id)
        ).scalars().all()
        for s in sheets:
            s.connection_status = "owner_disconnected"
        session.execute(m.SyncQueueItem.__table__.delete().where(m.SyncQueueItem.user_id == user_id))
        session.commit()
        logger.info("[GOOGLE DISCONNECT][DB] Tokens cleared, spreadsheet link released, sync queue cleared for user_id=%s", user_id)


# --------------------------------------------------------------------------
# storage_settings
# --------------------------------------------------------------------------

def _settings_dict(row: m.StorageSettings) -> dict[str, Any]:
    return {
        "settings_id": row.settings_id, "user_id": row.user_id, "storage_mode": row.storage_mode,
        "spreadsheet_mode": row.spreadsheet_mode, "single_spreadsheet_id": row.single_spreadsheet_id,
        "lotto_spreadsheet_id": row.lotto_spreadsheet_id, "color_games_spreadsheet_id": row.color_games_spreadsheet_id,
        "legacy_spreadsheet_id": row.legacy_spreadsheet_id, "sync_direction": row.sync_direction,
        "automatic_sync": bool(row.automatic_sync), "offline_fallback": bool(row.offline_fallback),
        "last_sync_at": row.last_sync_at,
    }


def get_storage_settings(user_id: str) -> dict[str, Any]:
    get_or_create_user(user_id)
    with get_session() as session:
        row = session.execute(
            select(m.StorageSettings).where(m.StorageSettings.user_id == user_id)
        ).scalar_one_or_none()
        return _settings_dict(row) if row else {}


def update_storage_settings(user_id: str, **fields: Any) -> dict[str, Any]:
    get_or_create_user(user_id)
    allowed = {
        "storage_mode", "spreadsheet_mode", "single_spreadsheet_id", "lotto_spreadsheet_id",
        "color_games_spreadsheet_id", "legacy_spreadsheet_id", "sync_direction",
        "automatic_sync", "offline_fallback", "last_sync_at",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    with get_session() as session:
        row = session.execute(
            select(m.StorageSettings).where(m.StorageSettings.user_id == user_id)
        ).scalar_one_or_none()
        if not row:
            row = m.StorageSettings(user_id=user_id)
            session.add(row)
        for k, v in updates.items():
            setattr(row, k, v)
        row.updated_at = datetime.utcnow()
        session.commit()
        return _settings_dict(row)


# --------------------------------------------------------------------------
# google_spreadsheets ("user_spreadsheets" in the old schema)
# --------------------------------------------------------------------------

def _spreadsheet_dict(row: m.GoogleSpreadsheet) -> dict[str, Any]:
    return {
        "record_id": row.record_id, "user_id": row.user_id, "spreadsheet_type": row.spreadsheet_type,
        "spreadsheet_id": row.spreadsheet_id, "spreadsheet_name": row.spreadsheet_name,
        "spreadsheet_url": row.spreadsheet_url, "owner_email": row.owner_email,
        "connection_status": row.connection_status, "created_by_app": bool(row.created_by_app),
        "last_validated_at": row.last_validated_at, "last_synced_at": row.last_synced_at,
    }


def save_user_spreadsheet(
    user_id: str, spreadsheet_type: str, spreadsheet_id: str, spreadsheet_name: str,
    spreadsheet_url: str, owner_email: Optional[str] = None,
) -> dict[str, Any]:
    now = _now()
    with get_session() as session:
        row = session.execute(
            select(m.GoogleSpreadsheet).where(
                m.GoogleSpreadsheet.user_id == user_id, m.GoogleSpreadsheet.spreadsheet_type == spreadsheet_type
            )
        ).scalar_one_or_none()
        if row:
            row.spreadsheet_id = spreadsheet_id
            row.spreadsheet_name = spreadsheet_name
            row.spreadsheet_url = spreadsheet_url
            row.owner_email = owner_email
            row.connection_status = "connected"
            row.last_validated_at = now
        else:
            row = m.GoogleSpreadsheet(
                user_id=user_id, spreadsheet_type=spreadsheet_type, spreadsheet_id=spreadsheet_id,
                spreadsheet_name=spreadsheet_name, spreadsheet_url=spreadsheet_url, owner_email=owner_email,
                connection_status="connected", created_by_app=True, last_validated_at=now,
            )
            session.add(row)
        session.commit()
        logger.info("[GOOGLE CONNECT][DB] Spreadsheet saved — id=%s type=%s user_id=%s", spreadsheet_id, spreadsheet_type, user_id)
        return _spreadsheet_dict(row)


def get_user_spreadsheet(user_id: str, spreadsheet_type: str = "single") -> Optional[dict[str, Any]]:
    with get_session() as session:
        row = session.execute(
            select(m.GoogleSpreadsheet).where(
                m.GoogleSpreadsheet.user_id == user_id, m.GoogleSpreadsheet.spreadsheet_type == spreadsheet_type
            )
        ).scalar_one_or_none()
        return _spreadsheet_dict(row) if row else None


def list_user_spreadsheets(user_id: str) -> list[dict[str, Any]]:
    with get_session() as session:
        rows = session.execute(select(m.GoogleSpreadsheet).where(m.GoogleSpreadsheet.user_id == user_id)).scalars().all()
        return [_spreadsheet_dict(r) for r in rows]


def disconnect_user_spreadsheet(user_id: str, spreadsheet_type: str = "single") -> bool:
    with get_session() as session:
        row = session.execute(
            select(m.GoogleSpreadsheet).where(
                m.GoogleSpreadsheet.user_id == user_id, m.GoogleSpreadsheet.spreadsheet_type == spreadsheet_type
            )
        ).scalar_one_or_none()
        if not row:
            return False
        session.delete(row)
        session.commit()
        return True


def touch_spreadsheet_synced(user_id: str, spreadsheet_type: str = "single") -> None:
    with get_session() as session:
        row = session.execute(
            select(m.GoogleSpreadsheet).where(
                m.GoogleSpreadsheet.user_id == user_id, m.GoogleSpreadsheet.spreadsheet_type == spreadsheet_type
            )
        ).scalar_one_or_none()
        if row:
            row.last_synced_at = _now()
            session.commit()


def mark_spreadsheet_validated(user_id: str, connection_status: str, spreadsheet_type: str = "single") -> None:
    with get_session() as session:
        row = session.execute(
            select(m.GoogleSpreadsheet).where(
                m.GoogleSpreadsheet.user_id == user_id, m.GoogleSpreadsheet.spreadsheet_type == spreadsheet_type
            )
        ).scalar_one_or_none()
        if row:
            row.last_validated_at = _now()
            row.connection_status = connection_status
            session.commit()


# --------------------------------------------------------------------------
# sync_queue
# --------------------------------------------------------------------------

def _queue_dict(row: m.SyncQueueItem) -> dict[str, Any]:
    return {
        "queue_id": row.queue_id, "user_id": row.user_id, "record_id": row.record_id,
        "record_type": row.record_type, "operation": row.operation, "destination": row.destination,
        "payload_json": json.dumps(row.payload) if row.payload is not None else "{}",
        "status": row.status, "attempt_count": row.attempts, "last_error": row.last_error,
        "next_retry_at": row.next_attempt_at,
    }


def enqueue_sync_item(
    user_id: str, record_id: str, record_type: str, payload: dict[str, Any],
    operation: str = "upsert", destination: str = "google_sheets",
) -> dict[str, Any]:
    now = _now()
    with get_session() as session:
        row = session.execute(
            select(m.SyncQueueItem).where(
                m.SyncQueueItem.user_id == user_id, m.SyncQueueItem.record_id == record_id,
                m.SyncQueueItem.record_type == record_type, m.SyncQueueItem.destination == destination,
            )
        ).scalar_one_or_none()
        if row:
            row.payload = payload
            row.operation = operation
            if row.status != "completed":
                row.status = "pending"
                row.next_attempt_at = now
            row.updated_at = datetime.utcnow()
        else:
            row = m.SyncQueueItem(
                user_id=user_id, record_id=record_id, record_type=record_type, operation=operation,
                destination=destination, payload=payload, status="pending", attempts=0, next_attempt_at=now,
            )
            session.add(row)
        session.commit()
        return _queue_dict(row)


def get_due_queue_items(user_id: Optional[str] = None, limit: int = 25) -> list[dict[str, Any]]:
    now = _now()
    with get_session() as session:
        stmt = select(m.SyncQueueItem).where(
            m.SyncQueueItem.status == "pending", m.SyncQueueItem.next_attempt_at <= now
        )
        if user_id:
            stmt = stmt.where(m.SyncQueueItem.user_id == user_id)
        stmt = stmt.order_by(m.SyncQueueItem.created_at.asc()).limit(limit)
        rows = session.execute(stmt).scalars().all()
        return [_queue_dict(r) for r in rows]


def mark_queue_item_processing(queue_id: str) -> None:
    with get_session() as session:
        row = session.get(m.SyncQueueItem, queue_id)
        if row:
            row.status = "processing"
            row.updated_at = datetime.utcnow()
            session.commit()


def mark_queue_item_completed(queue_id: str) -> None:
    with get_session() as session:
        row = session.get(m.SyncQueueItem, queue_id)
        if row:
            row.status = "completed"
            row.updated_at = datetime.utcnow()
            session.commit()


def mark_queue_item_failed(queue_id: str, error: str) -> str:
    with get_session() as session:
        row = session.get(m.SyncQueueItem, queue_id)
        if not row:
            return "pending"
        attempt = (row.attempts or 0) + 1
        if attempt > len(RETRY_SCHEDULE_SECONDS):
            row.status = "dead_letter"
            row.attempts = attempt
            row.last_error = error[:500]
            row.updated_at = datetime.utcnow()
            session.commit()
            return "dead_letter"
        delay = RETRY_SCHEDULE_SECONDS[attempt - 1]
        row.status = "pending"
        row.attempts = attempt
        row.last_error = error[:500]
        row.next_attempt_at = (datetime.now() + timedelta(seconds=delay)).strftime("%Y-%m-%d %H:%M:%S")
        row.updated_at = datetime.utcnow()
        session.commit()
        return "pending"


def recover_stuck_processing_items(older_than_seconds: int = 600) -> int:
    cutoff = (datetime.now() - timedelta(seconds=older_than_seconds)).strftime("%Y-%m-%d %H:%M:%S")
    with get_session() as session:
        rows = session.execute(
            select(m.SyncQueueItem).where(m.SyncQueueItem.status == "processing")
        ).scalars().all()
        count = 0
        for row in rows:
            updated_str = str(row.updated_at)[:19] if row.updated_at else ""
            if updated_str < cutoff:
                row.status = "pending"
                row.updated_at = datetime.utcnow()
                count += 1
        session.commit()
        return count


def queue_status_counts(user_id: str) -> dict[str, int]:
    with get_session() as session:
        rows = session.execute(
            select(m.SyncQueueItem.status, sa_func.count(m.SyncQueueItem.queue_id))
            .where(m.SyncQueueItem.user_id == user_id).group_by(m.SyncQueueItem.status)
        ).all()
    counts = {"pending": 0, "processing": 0, "completed": 0, "failed": 0, "dead_letter": 0}
    for status, c in rows:
        counts[status] = c
    return counts


def list_failed_queue_items(user_id: str) -> list[dict[str, Any]]:
    with get_session() as session:
        rows = session.execute(
            select(m.SyncQueueItem).where(
                m.SyncQueueItem.user_id == user_id, m.SyncQueueItem.status == "dead_letter"
            ).order_by(m.SyncQueueItem.updated_at.desc())
        ).scalars().all()
        return [_queue_dict(r) for r in rows]


def requeue_dead_letter_items(user_id: str) -> int:
    now = _now()
    with get_session() as session:
        rows = session.execute(
            select(m.SyncQueueItem).where(
                m.SyncQueueItem.user_id == user_id, m.SyncQueueItem.status == "dead_letter"
            )
        ).scalars().all()
        for row in rows:
            row.status = "pending"
            row.attempts = 0
            row.last_error = None
            row.next_attempt_at = now
            row.updated_at = datetime.utcnow()
        session.commit()
        return len(rows)
