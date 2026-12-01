"""Shared path constants — kept in their own tiny module to avoid import cycles
between crypto.py and db.py (both need OAUTH_DIR before either is fully loaded)."""

from __future__ import annotations

import os

from storage.excel_manager import STORAGE_DIR

OAUTH_DIR = STORAGE_DIR / "oauth"
if os.environ.get("SUPRALOTTO_D1", "").strip() != "1":
    OAUTH_DIR.mkdir(parents=True, exist_ok=True)
APP_DB = OAUTH_DIR / "app.db"
