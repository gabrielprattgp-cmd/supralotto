"""Shared path constants — kept in their own tiny module to avoid import cycles
between crypto.py and db.py (both need OAUTH_DIR before either is fully loaded)."""

from __future__ import annotations

from storage.excel_manager import STORAGE_DIR

OAUTH_DIR = STORAGE_DIR / "oauth"
OAUTH_DIR.mkdir(parents=True, exist_ok=True)
APP_DB = OAUTH_DIR / "app.db"
