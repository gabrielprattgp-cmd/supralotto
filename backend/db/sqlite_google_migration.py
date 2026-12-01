"""
backend/db/sqlite_google_migration.py

One-time, idempotent migration of the OLD SQLite Google-integration
database (storage/oauth/app.db, written by google_sheets/db_sqlite.py) into
PostgreSQL (backend/db/models.py). Run automatically at app startup when
DATABASE_URL is set (see app.py) — safe to call on every boot: rows are
matched by their original primary key (user_id / connection_id / record_id
/ queue_id / settings_id) and skipped if already present, so a second run
is a fast no-op.

This reads storage/oauth/app.db DIRECTLY via sqlite3 (not through
google_sheets.db, which — once DATABASE_URL is set — no longer talks to
SQLite at all) so the old data can still be recovered even after the
dispatcher has switched over.

Encrypted token blobs are copied byte-for-byte (still encrypted with the
same TOKEN_ENCRYPTION_KEY) — no decrypt/re-encrypt round-trip, so this
migration cannot leak or corrupt a token even if it's interrupted midway.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from . import models as m
from .session import get_session

logger = logging.getLogger("supralotto.sqlite_google_migration")


def _old_sqlite_path() -> Path:
    from google_sheets.settings_store_paths import APP_DB
    return APP_DB


def _read_all(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []  # table doesn't exist in this old DB — nothing to migrate


def migrate_google_data() -> dict[str, int]:
    old_db_path = _old_sqlite_path()
    if not old_db_path.exists():
        logger.info("[SQLITE->DB MIGRATION] No old SQLite app.db found at %s — nothing to migrate.", old_db_path)
        return {"users": 0, "google_connections": 0, "storage_settings": 0, "spreadsheets": 0, "sync_queue": 0}

    counts = {"users": 0, "google_connections": 0, "storage_settings": 0, "spreadsheets": 0, "sync_queue": 0}
    conn = sqlite3.connect(str(old_db_path))
    try:
        old_users = _read_all(conn, "users")
        old_connections = _read_all(conn, "google_connections")
        old_settings = _read_all(conn, "user_storage_settings")
        old_spreadsheets = _read_all(conn, "user_spreadsheets")
        old_queue = _read_all(conn, "sync_queue")
    finally:
        conn.close()

    with get_session() as session:
        # --- users (must migrate first — everything else FKs to user_id) ---
        existing_user_ids = {u.user_id for u in session.query(m.User.user_id).all()} if old_users else set()
        for row in old_users:
            if row["user_id"] in existing_user_ids:
                continue
            session.add(m.User(
                user_id=row["user_id"], public_user_id=row.get("public_user_id"),
                username=row.get("username"), email=row.get("email"),
                status=row.get("status", "active"),
            ))
            counts["users"] += 1
        session.commit()

        # --- google_connections ---
        existing_conn_users = {c.user_id for c in session.query(m.GoogleConnection.user_id).all()}
        for row in old_connections:
            if row["user_id"] in existing_conn_users:
                continue
            session.add(m.GoogleConnection(
                user_id=row["user_id"], google_account_id=row.get("google_account_id"),
                google_email=row.get("google_email"), google_display_name=row.get("google_display_name"),
                google_profile_picture=row.get("google_profile_picture"),
                encrypted_access_token=row.get("encrypted_access_token"),
                encrypted_refresh_token=row.get("encrypted_refresh_token"),
                token_expiry=row.get("token_expiry"), granted_scopes=row.get("granted_scopes"),
                connection_status=row.get("connection_status", "not_connected"),
                connected_at=row.get("connected_at"), last_refreshed_at=row.get("last_refreshed_at"),
                last_error=row.get("last_error"),
            ))
            counts["google_connections"] += 1
        session.commit()

        # --- user_storage_settings -> storage_settings ---
        existing_settings_users = {s.user_id for s in session.query(m.StorageSettings.user_id).all()}
        for row in old_settings:
            if row["user_id"] in existing_settings_users:
                continue
            session.add(m.StorageSettings(
                user_id=row["user_id"], storage_mode=row.get("storage_mode", "hybrid"),
                spreadsheet_mode=row.get("spreadsheet_mode"),
                single_spreadsheet_id=row.get("single_spreadsheet_id"),
                lotto_spreadsheet_id=row.get("lotto_spreadsheet_id"),
                color_games_spreadsheet_id=row.get("color_games_spreadsheet_id"),
                legacy_spreadsheet_id=row.get("legacy_spreadsheet_id"),
                sync_direction=row.get("sync_direction"),
                automatic_sync=bool(row.get("automatic_sync", 1)),
                offline_fallback=bool(row.get("offline_fallback", 1)),
                last_sync_at=row.get("last_sync_at"),
            ))
            counts["storage_settings"] += 1
        session.commit()

        # --- user_spreadsheets -> google_spreadsheets ---
        existing_sheet_keys = {
            (s.user_id, s.spreadsheet_type)
            for s in session.query(m.GoogleSpreadsheet.user_id, m.GoogleSpreadsheet.spreadsheet_type).all()
        }
        for row in old_spreadsheets:
            key = (row["user_id"], row.get("spreadsheet_type", "single"))
            if key in existing_sheet_keys:
                continue  # never create a duplicate spreadsheet link
            session.add(m.GoogleSpreadsheet(
                user_id=row["user_id"], spreadsheet_type=row.get("spreadsheet_type", "single"),
                spreadsheet_id=row["spreadsheet_id"], spreadsheet_name=row.get("spreadsheet_name"),
                spreadsheet_url=row.get("spreadsheet_url"), owner_email=row.get("owner_email"),
                connection_status=row.get("connection_status", "connected"),
                created_by_app=bool(row.get("created_by_app", 1)),
                last_validated_at=row.get("last_validated_at"), last_synced_at=row.get("last_synced_at"),
            ))
            counts["spreadsheets"] += 1
        session.commit()

        # --- sync_queue ---
        existing_queue_keys = {
            (q.user_id, q.record_id, q.record_type, q.destination)
            for q in session.query(
                m.SyncQueueItem.user_id, m.SyncQueueItem.record_id,
                m.SyncQueueItem.record_type, m.SyncQueueItem.destination,
            ).all()
        }
        import json
        for row in old_queue:
            key = (row["user_id"], row["record_id"], row["record_type"], row.get("destination", "google_sheets"))
            if key in existing_queue_keys:
                continue
            try:
                payload = json.loads(row.get("payload_json") or "{}")
            except (TypeError, ValueError):
                payload = {}
            session.add(m.SyncQueueItem(
                user_id=row["user_id"], record_id=row["record_id"], record_type=row["record_type"],
                operation=row.get("operation", "upsert"), destination=row.get("destination", "google_sheets"),
                payload=payload, status=row.get("status", "pending"),
                attempts=row.get("attempt_count", 0), last_error=row.get("last_error"),
                next_attempt_at=row.get("next_retry_at"),
            ))
            counts["sync_queue"] += 1
        session.commit()

    logger.info("[SQLITE->DB MIGRATION] Google data: %s", counts)
    return counts


def run_startup_migration() -> None:
    try:
        result = migrate_google_data()
        logger.info("[SQLITE->DB MIGRATION] Startup migration complete: %s", result)
    except Exception as exc:
        logger.error("[SQLITE->DB MIGRATION ERROR] Startup migration failed (app will continue booting): %s", exc)
