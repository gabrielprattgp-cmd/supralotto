"""Cloudflare Python API backed by the DB binding; served through Pages."""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ["SUPRALOTTO_D1"] = "1"
os.environ["SUPRALOTTO_STAGING"] = "0"

from flask import Response, jsonify, request  # noqa: E402
from pyodide.ffi import run_sync  # noqa: E402
from workers import wsgi  # noqa: E402

from app import app  # noqa: E402


class WorkerSecretsMiddleware:
    """Expose Cloudflare secret bindings before Flask handles a request.

    Workers secrets are available on the WSGI ``workers.env`` binding, not
    through ``os.environ`` at module import time. Flask needs its signing
    key before its session interface runs, so copy the configured secret
    into the app immediately before each request enters Flask.
    """

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        worker_env = environ.get("workers.env")
        session_secret = getattr(worker_env, "SESSION_SECRET", None)
        if not session_secret:
            body = b'{"success":false,"error":"Cloudflare SESSION_SECRET is not configured."}'
            start_response(
                "503 Service Unavailable",
                [
                    ("Content-Type", "application/json"),
                    ("Cache-Control", "no-store"),
                    ("Content-Length", str(len(body))),
                ],
            )
            return [body]

        app.secret_key = str(session_secret)
        app.config["SESSION_COOKIE_SECURE"] = True
        for name in (
            "TOKEN_ENCRYPTION_KEY",
            "SUPRALOTTO_SITE_PASSWORD",
            "SUPRALOTTO_ADMIN_PASSWORD",
            "SUPRALOTTO_ADMIN_ID",
            "ADMIN_SECRET",
            "GEMINI_API_KEY",
            "GROQ_API_KEY",
            "GROQ_MODEL",
            "APP_BASE_URL",
            "FRONTEND_URL",
            "GOOGLE_CLIENT_ID",
            "GOOGLE_CLIENT_SECRET",
            "GOOGLE_REDIRECT_URI",
        ):
            value = getattr(worker_env, name, None)
            if value:
                os.environ[name] = str(value)

        return self.wsgi_app(environ, start_response)


@app.get("/__migration/health")
@app.get("/api/cloudflare-health")
def migration_health():
    """Read-only readiness probe; confirms the Worker can see its D1 binding."""
    try:
        env = request.environ["workers.env"]
        result = run_sync(env.DB.prepare("SELECT 1 AS ok").first())
        return jsonify({"success": True, "staging": False, "d1": bool(result), "site_login_configured": bool(os.environ.get("SUPRALOTTO_SITE_PASSWORD"))})
    except Exception as exc:
        app.logger.exception("Cloudflare staging D1 health probe failed")
        return jsonify({"success": False, "staging": False, "error": type(exc).__name__}), 503


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_frontend(path: str):
    # Keep API/auth typos as API 404s; never turn them into the SPA HTML.
    if path == "api" or path.startswith("api/") or path == "auth" or path.startswith("auth/"):
        return jsonify({"success": False, "error": "Not found"}), 404
    assets = request.environ["workers.env"].ASSETS
    asset_response = run_sync(assets.fetch(f"https://assets.local/{path}"))
    body = run_sync(asset_response.bytes())
    return Response(body, status=asset_response.status, headers=asset_response.headers)


app.wsgi_app = WorkerSecretsMiddleware(app.wsgi_app)
Default = wsgi.entrypoint(app)
