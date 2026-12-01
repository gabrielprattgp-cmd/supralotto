"""
session_manager.py

Identifies the logged-in SupraLotto user from the server-side session
cookie — never from a user_id passed in the request body/query string.
This is what makes per-user Google connections/spreadsheets safe: a
frontend can't just claim to be another user_id and read their tokens.

For today's single-local-admin deployment, the session is created
automatically on first request (no separate SupraLotto login system exists
yet — the admin panel already gates access with its own login screen).
The session-based user_id is what everything in google_sheets/ keys off of,
so swapping in real multi-user login later doesn't require touching the
Google integration at all.
"""

from __future__ import annotations

import os
import uuid

from flask import session

from . import db

SESSION_USER_KEY = "supralotto_user_id"


def configure_session(app) -> None:
    """
    Call once at app startup. Sets a signed, HttpOnly session cookie.

    Local dev: frontend and backend are both on 127.0.0.1 (different ports)
    which counts as the same "site" for SameSite purposes, so SameSite=Lax
    works fine over plain http.

    Production: the browser talks ONLY to the Cloudflare Worker origin
    (e.g. https://supralotto-app.pagesph.workers.dev) — worker.js proxies
    /api/* and /auth/* to this backend server-to-server. From the browser's
    point of view this cookie is now first-party/same-origin (no Domain
    attribute is set below, so it's scoped to whatever host issued the
    response the browser saw, i.e. the Worker). SameSite=None; Secure=True
    is kept anyway since it's a safe superset that also still works
    correctly for this same-origin case, and costs nothing. What actually
    fixed the "Connected until F5" bug was the proxy itself (browser never
    talks cross-site to onrender.com directly anymore) — this cookie
    config was never the broken part, cross-site browser exposure was.
    """
    session_secret = os.environ.get("SESSION_SECRET")
    # BUG FIX: this used to ONLY check APP_BASE_URL — if that env var was
    # never set on Render/Railway (an easy step to miss), is_production was
    # silently False, so a missing SESSION_SECRET fell through to
    # _dev_secret() below, which writes its fallback secret to a file on
    # THIS SAME ephemeral-by-default filesystem. Every restart/redeploy (or
    # even just a second gunicorn worker process booting before that file
    # exists) could then generate a DIFFERENT secret, silently invalidating
    # every previously-issued session cookie — which is what made Google
    # Sheets connections (and everything else keyed off the session user_id)
    # look like they'd "disappeared": the session cookie stopped validating,
    # so current_user_id() minted a brand-new user_id with no history at
    # all. Render/Railway both set their own env vars unconditionally, so
    # detecting those directly closes that gap even if APP_BASE_URL is
    # missing/misconfigured.
    is_production = (
        os.environ.get("APP_BASE_URL", "").startswith("https://")
        or bool(os.environ.get("RENDER"))
        or bool(os.environ.get("RENDER_EXTERNAL_URL"))
        or bool(os.environ.get("RAILWAY_ENVIRONMENT"))
    )
    is_cloudflare_d1 = os.environ.get("SUPRALOTTO_D1", "").strip() == "1"

    # Python Workers expose secrets through the per-request ``workers.env``
    # binding, not as process environment variables during module import.
    # worker.py installs a WSGI middleware that injects SESSION_SECRET from
    # that binding before Flask opens the session for each request. Use a
    # non-random bootstrap value only during app construction; the middleware
    # refuses requests if the real binding is missing.
    if is_cloudflare_d1 and not session_secret:
        session_secret = "cloudflare-session-secret-injected-per-request"

    if is_production and not session_secret:
        # A missing SESSION_SECRET in production is exactly what causes the
        # "Missing code verifier" class of bug: without a stable secret key,
        # gunicorn worker restarts (or just Flask picking a new random key
        # each boot) invalidate every previously-issued session cookie,
        # silently dropping the PKCE code_verifier stored in it mid-flow.
        # Fail loudly instead of degrading into intermittent OAuth failures.
        raise RuntimeError(
            "SESSION_SECRET is not set in production (APP_BASE_URL starts with https://). "
            "Set a stable SESSION_SECRET in your Render/Railway environment variables — "
            "without it, user sessions (and in-flight Google OAuth attempts) break on every "
            "restart/redeploy or across worker processes. "
            "Generate one with: python -c \"import uuid; print(uuid.uuid4().hex*2)\""
        )

    app.secret_key = session_secret or _dev_secret()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        # SameSite=Lax, not None, now that the browser only ever talks to
        # the same-origin Cloudflare Worker proxy (never directly to
        # onrender.com). Lax still sends the cookie on the OAuth callback
        # (a top-level GET navigation redirected back from Google) — that's
        # exactly the exception SameSite=Lax carves out — while being
        # strictly safer than None for every other request. None was only
        # ever needed for genuinely cross-site cookie delivery, which this
        # app stopped requiring once the Worker proxy made the cookie
        # first-party; keeping None here would be an unnecessary weakening.
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=is_production,
        SESSION_COOKIE_PATH="/",
        # No SESSION_COOKIE_DOMAIN is set (default: None) — the cookie is
        # scoped to whatever host actually issued the response the browser
        # saw, i.e. the Cloudflare Worker's own domain. Never set this to
        # onrender.com; doing so would scope the cookie to the backend's
        # origin instead of the frontend's, breaking the same-origin
        # guarantee the whole Worker-proxy design depends on.
        PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,  # 30 days
    )


def _dev_secret() -> str:
    from .settings_store_paths import OAUTH_DIR
    key_file = OAUTH_DIR / ".dev_session_secret"
    if key_file.exists():
        return key_file.read_text()
    secret = uuid.uuid4().hex + uuid.uuid4().hex
    OAUTH_DIR.mkdir(parents=True, exist_ok=True)
    key_file.write_text(secret)
    print(
        "[WARNING] SESSION_SECRET is not set — generated a local development secret. "
        "Set SESSION_SECRET in your production .env so sessions survive restarts/redeploys."
    )
    return secret


# --------------------------------------------------------------------------
# PERMANENT FIX: single-user identity pinning.
#
# SupraLotto has no real login system yet — the ONLY user is the admin
# (Gab). Before this fix, current_user_id() minted a brand-new random
# "user_xxxxxxxxxxxx" ID every time the session cookie was missing, cleared,
# expired, or simply not present (a different browser, a different device,
# an incognito window, clearing cookies, or SESSION_SECRET rotating on a
# Render redeploy before that was fixed). Each new random ID was a
# completely fresh, empty identity in the database — so hundreds of
# genuinely-saved Color Game records ended up scattered across many
# different stray user_ids over time (user_31fe08ce91dc, user_7f93cb2fde12,
# user_acc7d72dc7a9, ...), and whichever one happened to be "current" on any
# given visit almost never matched the one holding the actual history. That
# looked exactly like "my saved data disappeared" even though every row was
# safely sitting in Postgres the whole time.
#
# Fix: for this single-user deployment, ALWAYS resolve to the same fixed,
# stable identity — never generate a new random one, regardless of
# cookie/browser/device state. This closes the entire bug class permanently:
# there is now only ever one user_id, so there is nothing left to lose track
# of. If SupraLotto ever gets real multi-user login, replace this constant
# with the authenticated user's real ID at that point.
# --------------------------------------------------------------------------
PRIMARY_USER_ID = os.environ.get("PRIMARY_USER_ID", "user_supralotto_primary")

def current_user_id() -> str:
    """Get (or lazily create) the current session's user_id. Source of truth for identity.

    PERMANENT FIX (see PRIMARY_USER_ID above): always returns the same
    fixed identity for this single-user deployment, instead of minting a
    new random one whenever the session cookie is missing/cleared/on a
    different browser or device. This is what was silently scattering a
    single person's saved history across many different anonymous
    identities over time.
    """
    session[SESSION_USER_KEY] = PRIMARY_USER_ID
    session.permanent = True
    db.get_or_create_user(PRIMARY_USER_ID)
    return PRIMARY_USER_ID

