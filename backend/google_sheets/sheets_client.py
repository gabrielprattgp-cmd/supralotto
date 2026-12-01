"""
sheets_client.py

Builds a Google Sheets API client using the CONNECTED USER'S OWN
credentials (refreshed via oauth_manager.refresh_google_credentials).
Every spreadsheet created or written through this client belongs to that
user's Google Drive — SupraLotto never uses a service account or its own
developer credentials to own user data.

Includes retry-with-exponential-backoff for transient/quota errors, and
batch helpers so worksheet creation/formatting doesn't make one API call
per cell.
"""

from __future__ import annotations

import random
import time
from typing import Any, Callable, TypeVar

import httplib2
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from . import oauth_manager

T = TypeVar("T")

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

# Performance spec Section 8: "Google Sheets API: 8-10 seconds per attempt,
# no external Google call inside the user-facing save request." This client
# is only ever invoked from background jobs now (see result_pipeline.py's
# _run_job wrapping), but every individual HTTP attempt still needs its own
# hard socket timeout so a hung Google request can't stall a background
# thread indefinitely — with_retry()'s backoff loop then bounds total wall
# time across attempts on top of this.
GOOGLE_API_TIMEOUT_SECONDS = 10


def get_sheets_service(user_id: str):
    creds = oauth_manager.refresh_google_credentials(user_id)
    authorized_http = AuthorizedHttp(creds, http=httplib2.Http(timeout=GOOGLE_API_TIMEOUT_SECONDS))
    return build("sheets", "v4", http=authorized_http, cache_discovery=False)


def with_retry(fn: Callable[[], T], max_attempts: int = 5) -> T:
    """Exponential backoff retry for transient Google API errors (quota/5xx)."""
    attempt = 0
    while True:
        try:
            return fn()
        except HttpError as exc:
            status = getattr(exc, "status_code", None) or (exc.resp.status if hasattr(exc, "resp") else None)
            attempt += 1
            if status not in RETRYABLE_STATUS_CODES or attempt >= max_attempts:
                raise
            sleep_for = min(2 ** attempt + random.uniform(0, 1), 30)
            time.sleep(sleep_for)
