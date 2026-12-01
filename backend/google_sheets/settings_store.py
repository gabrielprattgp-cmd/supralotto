"""
DEPRECATED — superseded by db.py (multi-user users/google_connections/
user_storage_settings/user_spreadsheets schema). Kept only so any stray
import doesn't hard-crash; not used anywhere in the current codebase.
Use `from google_sheets import db` instead.
"""
from . import db as _db  # noqa: F401
