"""
SupraLotto Google Sheets integration — multi-user, single platform OAuth
client, per-user encrypted tokens and spreadsheets.

Architecture:
    ONE SupraLotto OAuth Client (owner-configured, .env)
        -> user clicks "Connect Google Account"
        -> Google consent screen
        -> user approves
        -> SupraLotto stores THAT user's tokens (encrypted, DB row keyed by
           their server-side session user_id — never a frontend-supplied id)
        -> SupraLotto creates/connects a spreadsheet in THAT user's own
           Google Drive, using THEIR credentials (never a service account,
           never the developer's Drive, never a shared spreadsheet)

End users never touch Google Cloud Console, .env, or any developer tooling.
See README_GOOGLE_SHEETS.md for the one-time Application Owner Setup vs.
the four-click End-User Setup.

Local Excel storage (storage/*.xlsx) keeps working with or without Google
connected — this package only adds an optional additional/hybrid destination.
"""

from .db import initialize_db
from .session_manager import configure_session, current_user_id
from .oauth_manager import (
    start_google_oauth,
    handle_google_oauth_callback,
    get_connected_google_account,
    disconnect_google_account,
    refresh_google_credentials,
    GoogleNotConnectedError,
    GoogleOwnerConfigMissingError,
    OAuthStateError,
    OAuthAlreadyCompletedError,
)
from . import db as _db

def get_storage_settings(user_id: str):
    return _db.get_storage_settings(user_id)

def update_storage_settings(user_id: str, **fields):
    return _db.update_storage_settings(user_id, **fields)

def list_user_spreadsheets(user_id: str):
    return _db.list_user_spreadsheets(user_id)

def get_user_spreadsheet(user_id: str, spreadsheet_type: str = "single"):
    return _db.get_user_spreadsheet(user_id, spreadsheet_type)

def get_or_create_user(user_id: str, username: str = None):
    return _db.get_or_create_user(user_id, username)

def update_username(user_id: str, new_username: str):
    return _db.update_username(user_id, new_username)

def user_exists(user_id: str) -> bool:
    return _db.user_exists(user_id)

def list_all_google_connections(only_status: str = "connected"):
    return _db.list_all_google_connections(only_status)

from .spreadsheet_manager import (
    create_user_spreadsheet,
    connect_existing_spreadsheet,
    validate_spreadsheet_connection,
    disconnect_spreadsheet,
    ensure_user_spreadsheet,
    REQUIRED_WORKSHEETS,
)
from .lotto_sheets_storage import save_lotto_result_to_google
from .color_games_sheets_storage import (
    save_color_game_result_to_google, mark_color_game_result_deleted,
    save_color_game_history_to_google,
)
from .migration_service import migrate_excel_to_google
from .generic_sheet_writer import write_record_to_google_sheet

# Sync queue (backend/services/result_pipeline.py is the only intended
# caller of these — exposed here so it never has to reach into
# google_sheets.db directly).
def enqueue_sync_item(user_id: str, record_id: str, record_type: str, payload: dict, operation: str = "upsert", destination: str = "google_sheets"):
    return _db.enqueue_sync_item(user_id, record_id, record_type, payload, operation, destination)

def get_due_queue_items(user_id: str = None, limit: int = 25):
    return _db.get_due_queue_items(user_id, limit)

def mark_queue_item_processing(queue_id: str):
    return _db.mark_queue_item_processing(queue_id)

def mark_queue_item_completed(queue_id: str):
    return _db.mark_queue_item_completed(queue_id)

def mark_queue_item_failed(queue_id: str, error: str):
    return _db.mark_queue_item_failed(queue_id, error)

def recover_stuck_processing_items(older_than_seconds: int = 600):
    return _db.recover_stuck_processing_items(older_than_seconds)

def queue_status_counts(user_id: str):
    return _db.queue_status_counts(user_id)

def list_failed_queue_items(user_id: str):
    return _db.list_failed_queue_items(user_id)

def requeue_dead_letter_items(user_id: str):
    return _db.requeue_dead_letter_items(user_id)

__all__ = [
    "initialize_db", "configure_session", "current_user_id",
    "start_google_oauth", "handle_google_oauth_callback", "get_connected_google_account",
    "disconnect_google_account", "refresh_google_credentials",
    "GoogleNotConnectedError", "GoogleOwnerConfigMissingError",
    "user_exists", "list_all_google_connections",
    "get_storage_settings", "update_storage_settings", "list_user_spreadsheets", "get_user_spreadsheet",
    "create_user_spreadsheet", "connect_existing_spreadsheet", "validate_spreadsheet_connection",
    "disconnect_spreadsheet", "REQUIRED_WORKSHEETS",
    "save_lotto_result_to_google", "save_color_game_result_to_google", "mark_color_game_result_deleted",
    "save_color_game_history_to_google",
    "migrate_excel_to_google", "write_record_to_google_sheet",
    "enqueue_sync_item", "get_due_queue_items", "mark_queue_item_processing",
    "mark_queue_item_completed", "mark_queue_item_failed", "recover_stuck_processing_items",
    "queue_status_counts", "list_failed_queue_items", "requeue_dead_letter_items",
]
