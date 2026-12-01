"""
db.py

Dispatcher between the two Google-integration persistence backends:

    DATABASE_URL set   -> backend/db/google_repository.py (Postgres/Neon —
                           the ONLY backend used in production per the
                           "eliminate SQLite for Google persistence"
                           migration)
    DATABASE_URL unset -> db_sqlite.py (local dev fallback, unchanged
                           original implementation)

Every function this module used to define directly (get_or_create_user,
save_google_connection, get_google_connection, get_storage_settings,
save_user_spreadsheet, enqueue_sync_item, etc.) is now re-exported from
whichever backend module is active, under the SAME name — so
oauth_manager.py, session_manager.py, spreadsheet_manager.py,
color_games_sheets_storage.py, lotto_sheets_storage.py, and every
`gs.<wrapper>()` call in app.py keep working completely unchanged. The
OAuth flow, PKCE handling, and every call site's code are untouched by this
migration — only WHERE the row physically lives changed.
"""

from __future__ import annotations

import os

if os.environ.get("DATABASE_URL", "").strip() or os.environ.get("SUPRALOTTO_D1", "").strip() == "1":
    from db import google_repository as _impl
else:
    from . import db_sqlite as _impl

# Explicit re-export list (rather than `from _impl import *`) so static
# analysis / "go to definition" still resolves, and so a typo in either
# backend module surfaces as an AttributeError here at import time instead
# of a silent missing-function bug discovered only when a route is hit.
initialize_db = _impl.initialize_db
get_or_create_user = _impl.get_or_create_user
update_username = _impl.update_username
user_exists = _impl.user_exists

save_google_connection = _impl.save_google_connection
get_google_connection = _impl.get_google_connection
list_all_google_connections = _impl.list_all_google_connections
get_decrypted_tokens = _impl.get_decrypted_tokens
mark_connection_error = _impl.mark_connection_error
disconnect_google_connection = _impl.disconnect_google_connection

get_storage_settings = _impl.get_storage_settings
update_storage_settings = _impl.update_storage_settings

save_user_spreadsheet = _impl.save_user_spreadsheet
get_user_spreadsheet = _impl.get_user_spreadsheet
list_user_spreadsheets = _impl.list_user_spreadsheets
disconnect_user_spreadsheet = _impl.disconnect_user_spreadsheet
touch_spreadsheet_synced = _impl.touch_spreadsheet_synced
mark_spreadsheet_validated = _impl.mark_spreadsheet_validated

enqueue_sync_item = _impl.enqueue_sync_item
get_due_queue_items = _impl.get_due_queue_items
mark_queue_item_processing = _impl.mark_queue_item_processing
mark_queue_item_completed = _impl.mark_queue_item_completed
mark_queue_item_failed = _impl.mark_queue_item_failed
recover_stuck_processing_items = _impl.recover_stuck_processing_items
queue_status_counts = _impl.queue_status_counts
list_failed_queue_items = _impl.list_failed_queue_items
requeue_dead_letter_items = _impl.requeue_dead_letter_items

RETRY_SCHEDULE_SECONDS = _impl.RETRY_SCHEDULE_SECONDS

# `_now` is used nowhere outside this package's own modules that already
# have their own copy — not re-exported on purpose (internal helper).
