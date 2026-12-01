"""
oauth_manager.py

Google OAuth 2.0 using ONE platform-level client (Client ID + Secret)
configured once by the SupraLotto application owner in `.env`. End users
never see or configure any of this — they only click "Connect Google
Account" and approve access on Google's own consent screen.

    SupraLotto OAuth Client (one, owner-configured)
        -> user clicks Connect
        -> Google consent screen
        -> user approves
        -> SupraLotto stores THIS user's tokens (encrypted, DB-keyed by
           their session user_id)
        -> SupraLotto can create/use a spreadsheet in THIS user's Drive

Scopes requested (minimum necessary, documented):
    openid, .../userinfo.email, .../userinfo.profile
        -> identify the connected Google account (email, name, picture)
    .../auth/spreadsheets
        -> create/read/update spreadsheets in the user's own Drive
No Gmail, Calendar, Contacts, or full Drive scope is requested.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from flask import session
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request as GoogleAuthRequest
from google_auth_oauthlib.flow import Flow
from google.oauth2 import id_token as google_id_token

from . import db

logger = logging.getLogger("supralotto.oauth")

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/spreadsheets",
]

_DEV_REDIRECT = "http://127.0.0.1:5000/auth/google/callback"

# PKCE state/verifier are stored in the signed, HttpOnly, server-side-validated
# Flask session cookie (see session_manager.configure_session) — NOT in an
# in-memory dict. A plain module-level dict does not survive across gunicorn
# worker processes or restarts, and would let one worker generate a verifier
# that a different worker (handling the callback) can never see — which is
# exactly the "Missing code verifier" failure mode this fixes. The verifier
# is a short opaque string (~43-128 base64 chars), so it fits the ~4KB signed
# cookie comfortably; if this app later needs to move off cookie-based
# sessions (e.g. Flask-Session + Redis) for other reasons, this code doesn't
# need to change — only configure_session()'s backend would.
SESSION_STATE_KEY = "google_oauth_state"
SESSION_VERIFIER_KEY = "google_code_verifier"
SESSION_STARTED_AT_KEY = "google_oauth_started_at"
SESSION_ATTEMPT_ID_KEY = "google_oauth_attempt_id"

# An OAuth attempt (state + verifier issued by start_google_oauth) is only
# ever valid for this long. A double-click, a user who takes a coffee break
# mid-consent-screen, or a genuinely abandoned tab all resolve the same
# way: the attempt simply expires and the next "Connect" click starts a
# clean one — never by silently reusing/mutating whatever was there before.
OAUTH_ATTEMPT_TTL_SECONDS = 10 * 60


class GoogleNotConnectedError(Exception):
    """Raised when an operation needs Google credentials but none are stored/valid."""


class GoogleOwnerConfigMissingError(Exception):
    """Raised when the APPLICATION OWNER hasn't configured GOOGLE_CLIENT_ID/SECRET yet.
    This should never be shown to an end user as an action they need to take."""


class OAuthStateError(GoogleNotConnectedError):
    """Raised when the OAuth 'state' param or PKCE code_verifier is missing/invalid/expired —
    e.g. the callback was replayed, the session cookie was lost, or the flow took too long."""


class OAuthAlreadyCompletedError(GoogleNotConnectedError):
    """
    Raised specifically when a callback URL is hit a second time (no
    in-flight attempt left in the session) AND the user already has a valid
    Google connection on file — i.e. this sign-in already succeeded once.
    Kept distinct from OAuthStateError so the frontend can treat this as a
    neutral/already-connected outcome rather than a scary red error banner.
    """


def _redirect_uri() -> str:
    return os.environ.get("GOOGLE_REDIRECT_URI", _DEV_REDIRECT)


def _client_config() -> dict[str, Any]:
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise GoogleOwnerConfigMissingError(
            "The SupraLotto application owner hasn't configured Google Sign-In yet "
            "(GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET missing from the server's .env). "
            "This is a one-time setup step for whoever runs/deploys SupraLotto — see "
            "README_GOOGLE_SHEETS.md, 'Application Owner Setup'. Regular users don't need to do anything here."
        )
    return {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [_redirect_uri()],
        }
    }


def start_google_oauth(user_id: str) -> str:
    """
    Build the Google consent-screen URL for this session's user, using a
    fresh PKCE code_verifier + code_challenge per attempt. The verifier and
    the OAuth 'state' are written into the signed session cookie so the
    callback (which may land on a different gunicorn worker/process) can
    retrieve the exact same verifier — a plain in-memory dict cannot
    guarantee that across workers/restarts.

    Each call REPLACES any previous in-flight attempt (a double-click, or
    "Connect" clicked again after cancelling Google's consent screen, both
    just start over cleanly) — this only ever touches the three temporary
    oauth_* session keys below, NEVER the user's saved PostgreSQL Google
    connection (google_connections table), which is a completely separate
    thing from an in-progress attempt.
    """
    # Clear only the stale attempt fields first — explicit and atomic
    # within this single request, so there's never a moment where an old
    # state/verifier pair and a new one could both be considered "current".
    session.pop(SESSION_STATE_KEY, None)
    session.pop(SESSION_VERIFIER_KEY, None)
    session.pop(SESSION_STARTED_AT_KEY, None)
    session.pop(SESSION_ATTEMPT_ID_KEY, None)

    flow = Flow.from_client_config(
        _client_config(), scopes=SCOPES, redirect_uri=_redirect_uri(),
        autogenerate_code_verifier=True,
    )
    auth_url, state = flow.authorization_url(
        access_type="offline",       # request a refresh_token
        prompt="consent",            # ensures a refresh_token even on repeat connects
        include_granted_scopes="true",
    )

    attempt_id = uuid.uuid4().hex[:12]
    session[SESSION_STATE_KEY] = state
    session[SESSION_VERIFIER_KEY] = flow.code_verifier
    session[SESSION_STARTED_AT_KEY] = datetime.now().isoformat()
    session[SESSION_ATTEMPT_ID_KEY] = attempt_id
    session.permanent = True
    session.modified = True  # belt-and-suspenders: guarantees Flask re-signs/re-sends the cookie even though the above are plain dict mutations it normally auto-detects

    logger.info(
        "[OAUTH START] user_id=%s attempt_id=%s state_exists=%s verifier_exists=%s",
        user_id, attempt_id, bool(state), bool(flow.code_verifier),
    )
    return auth_url


def handle_google_oauth_callback(full_callback_url: str, returned_state: str) -> dict[str, Any]:
    """
    Exchange the auth code for tokens using the SAME code_verifier generated
    during start_google_oauth (never a new one), fetch profile info, and
    store everything for the current session's user. Clears the stored
    state/verifier only after a successful exchange, so a replayed callback
    URL fails safely instead of silently reusing a spent verifier.

    CRITICAL invariant: nothing in this function's failure paths ever
    touches db.save_google_connection / db.disconnect_google_connection /
    db.mark_connection_error for an EXISTING connection. A failed or
    replayed callback only ever clears the temporary oauth_* session keys —
    a previously connected user must never be silently flipped to "Not
    Connected" just because a stale/duplicate callback URL was hit again.
    """
    user_id = current_user_id_for_callback()
    attempt_id = session.get(SESSION_ATTEMPT_ID_KEY)
    expected_state = session.get(SESSION_STATE_KEY)
    code_verifier = session.get(SESSION_VERIFIER_KEY)
    started_at_raw = session.get(SESSION_STARTED_AT_KEY)

    state_exists = expected_state is not None
    verifier_exists = code_verifier is not None
    state_matches = state_exists and returned_state == expected_state

    attempt_age = None
    is_expired = False
    if started_at_raw:
        try:
            started_at = datetime.fromisoformat(started_at_raw)
            attempt_age = (datetime.now() - started_at).total_seconds()
            is_expired = attempt_age > OAUTH_ATTEMPT_TTL_SECONDS
        except ValueError:
            is_expired = True  # unparseable timestamp — treat as expired, never as valid

    logger.info(
        "[OAUTH CALLBACK] user_id=%s attempt_id=%s state_match=%s verifier_exists=%s attempt_age=%s",
        user_id, attempt_id, state_matches, verifier_exists,
        f"{attempt_age:.1f}s" if attempt_age is not None else "unknown",
    )

    if not verifier_exists or not state_exists:
        # No in-flight attempt in THIS session at all — either it was never
        # started here, or (most commonly) this exact callback URL was
        # already successfully processed once and the one-time session keys
        # were already cleared below. Distinguish "probably already
        # connected" from "genuinely nothing happened" so the message the
        # user sees is accurate instead of always claiming their session
        # expired.
        existing = db.get_google_connection(user_id)
        if existing and existing.get("encrypted_access_token"):
            logger.info("[OAUTH FAILURE] reason_type=replayed_callback_already_connected")
            raise OAuthAlreadyCompletedError(
                "This sign-in link was already completed — your Google account is connected."
            )
        logger.warning("[OAUTH FAILURE] reason_type=missing_session_data")
        raise OAuthStateError(
            "Your Google sign-in session expired or the link was already used. Please click Connect Google Account again."
        )

    if is_expired:
        session.pop(SESSION_STATE_KEY, None)
        session.pop(SESSION_VERIFIER_KEY, None)
        session.pop(SESSION_STARTED_AT_KEY, None)
        session.pop(SESSION_ATTEMPT_ID_KEY, None)
        logger.warning("[OAUTH FAILURE] reason_type=attempt_expired")
        raise OAuthStateError(
            "This sign-in attempt took too long and expired. Please click Connect Google Account again."
        )

    if not state_matches:
        logger.warning("[OAUTH FAILURE] reason_type=state_mismatch")
        raise OAuthStateError("This authorization link is invalid or was already used. Please click Connect Google Account again.")

    flow = Flow.from_client_config(
        _client_config(), scopes=SCOPES, redirect_uri=_redirect_uri(),
        state=expected_state, code_verifier=code_verifier,
    )
    try:
        flow.fetch_token(authorization_response=full_callback_url)
    except Exception as exc:
        # Token exchange itself failed (e.g. the code was already redeemed —
        # Google's codes are single-use, so a genuinely double-processed
        # callback fails HERE, not before). Still never touches any
        # EXISTING saved connection — only the temporary attempt is left as
        # a candidate for the next explicit "Connect" click to overwrite.
        logger.error("[OAUTH FAILURE] reason_type=token_exchange_failed exception_type=%s", type(exc).__name__)
        raise
    creds = flow.credentials

    # Only clear the one-time state/verifier AFTER a successful exchange —
    # if fetch_token raised above, they're left in place; the user's very
    # next click of "Connect" (start_google_oauth) overwrites them cleanly
    # rather than us needing to distinguish "failed" from "still pending" state.
    session.pop(SESSION_STATE_KEY, None)
    session.pop(SESSION_VERIFIER_KEY, None)
    session.pop(SESSION_STARTED_AT_KEY, None)
    session.pop(SESSION_ATTEMPT_ID_KEY, None)
    session.modified = True

    email = name = picture = account_id = None
    if creds.id_token:
        try:
            claims = google_id_token.verify_oauth2_token(
                creds.id_token, GoogleAuthRequest(), os.environ.get("GOOGLE_CLIENT_ID")
            )
            email = claims.get("email")
            name = claims.get("name")
            picture = claims.get("picture")
            account_id = claims.get("sub")
        except Exception:
            pass  # non-fatal — connection still succeeds without displayed profile info

    expiry = creds.expiry.strftime("%Y-%m-%d %H:%M:%S") if creds.expiry else None
    db.save_google_connection(
        user_id=user_id,
        access_token=creds.token,
        refresh_token=creds.refresh_token,
        token_expiry=expiry,
        granted_scopes=creds.scopes or SCOPES,
        google_account_id=account_id,
        google_email=email,
        google_display_name=name,
        google_profile_picture=picture,
    )
    logger.info("[OAUTH SUCCESS] user_id=%s google_email=%s", user_id, email)

    # Automatic spreadsheet setup — per the "no manual setup" UX spec, a
    # normal user must never see Create New / Use Existing after connecting.
    # Reconnects an existing spreadsheet (repairing missing worksheets) or
    # silently creates "SupraLotto Personal Data" if this user has none yet.
    # Best-effort: a failure here must NOT fail the OAuth callback itself —
    # the account is still connected either way; spreadsheet setup can also
    # self-heal later via the same ensure_user_spreadsheet() call triggered
    # from the sync path (see color_games_sheets_storage.py's 404 handling).
    try:
        from .spreadsheet_manager import ensure_user_spreadsheet
        spreadsheet_result = ensure_user_spreadsheet(user_id)
        logger.info("[SPREADSHEET AUTO-SETUP] user_id=%s result_spreadsheet_id=%s",
                     user_id, spreadsheet_result.get("spreadsheet_id") if spreadsheet_result else None)
    except Exception as exc:
        logger.error("[SPREADSHEET AUTO-SETUP ERROR] user_id=%s error=%s (OAuth connect still succeeded)", user_id, exc)

    return {"user_id": user_id, "google_email": email}


def current_user_id_for_callback() -> str:
    """
    The callback lands on the SAME browser session that started the flow
    (same session cookie == same user_id), so we re-derive it the normal
    way rather than threading it through Google's redirect. Imported lazily
    to avoid a circular import with session_manager.
    """
    from .session_manager import current_user_id
    return current_user_id()


def refresh_google_credentials(user_id: str) -> Credentials:
    """Load this user's stored tokens, refresh if expired, return a live Credentials object."""
    tokens = db.get_decrypted_tokens(user_id)
    if not tokens or not tokens.get("access_token"):
        raise GoogleNotConnectedError("No Google account connected for this session. Use Connect Google Account first.")

    creds = Credentials(
        token=tokens["access_token"],
        refresh_token=tokens.get("refresh_token"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ.get("GOOGLE_CLIENT_ID"),
        client_secret=os.environ.get("GOOGLE_CLIENT_SECRET"),
        scopes=tokens.get("scopes") or SCOPES,
    )

    if not creds.valid:
        if creds.refresh_token:
            try:
                creds.refresh(GoogleAuthRequest())
                expiry = creds.expiry.strftime("%Y-%m-%d %H:%M:%S") if creds.expiry else None
                db.save_google_connection(
                    user_id=user_id, access_token=creds.token, refresh_token=None,  # keep existing refresh_token
                    token_expiry=expiry, granted_scopes=creds.scopes or SCOPES,
                )
                logger.info("[GOOGLE TOKEN] Access token refreshed user_id=%s", user_id)
            except Exception as exc:
                db.mark_connection_error(user_id, str(exc), status="reconnect_required")
                raise GoogleNotConnectedError(
                    "Your Google connection expired and needs to be reconnected. Click Reconnect Google Account."
                ) from exc
        else:
            db.mark_connection_error(user_id, "No refresh token", status="reconnect_required")
            raise GoogleNotConnectedError("Your Google session expired. Click Reconnect Google Account.")

    return creds


def get_connected_google_account(user_id: str) -> dict[str, Any]:
    """Read-only status for the UI. Never returns raw tokens."""
    conn_row = db.get_google_connection(user_id)
    if not conn_row or not conn_row.get("encrypted_access_token"):
        return {
            "connected": False,
            "connection_status": "not_connected",
            "google_email": None, "google_display_name": None, "google_profile_picture": None,
            "connected_at": None, "last_refreshed_at": None, "granted_scopes": [],
            "last_error": conn_row.get("last_error") if conn_row else None,
        }

    status = conn_row.get("connection_status", "connected")
    expiry = conn_row.get("token_expiry")
    if status == "connected" and expiry:
        try:
            if datetime.strptime(expiry, "%Y-%m-%d %H:%M:%S") < datetime.now() - timedelta(days=7):
                status = "expired"  # only flag as expired if it's been stale a while (short expiry is normal/auto-refreshed)
        except ValueError:
            pass

    return {
        "connected": True,
        "connection_status": status,
        "google_email": conn_row.get("google_email"),
        "google_display_name": conn_row.get("google_display_name"),
        "google_profile_picture": conn_row.get("google_profile_picture"),
        "connected_at": conn_row.get("connected_at"),
        "last_refreshed_at": conn_row.get("last_refreshed_at"),
        "granted_scopes": (conn_row.get("granted_scopes") or "").split(",") if conn_row.get("granted_scopes") else [],
        "last_error": conn_row.get("last_error"),
    }


def disconnect_google_account(user_id: str) -> dict[str, Any]:
    """
    Best-effort revoke with Google, wipe this user's stored tokens, mark
    connection disconnected. Their Google Sheet(s) are NEVER deleted — only
    SupraLotto's local access is removed. Reconnecting later resumes sync
    without creating duplicate spreadsheets (the spreadsheet ID is kept in
    user_spreadsheets).
    """
    tokens = db.get_decrypted_tokens(user_id)
    if tokens and tokens.get("access_token"):
        try:
            import requests
            requests.post(
                "https://oauth2.googleapis.com/revoke",
                params={"token": tokens["access_token"]},
                headers={"content-type": "application/x-www-form-urlencoded"},
                timeout=5,
            )
        except Exception:
            pass  # revocation is best-effort; local wipe below is what actually matters

    db.disconnect_google_connection(user_id)
    return {"disconnected": True}
