"""Cloudflare Python Worker entry point for the isolated migration staging app.

This is deliberately kept separate from the existing Render proxy Worker.
The API should not be exposed as a cutover until Neon data and runtime secrets
have been migrated and the routes have been verified on staging.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ["SUPRALOTTO_D1"] = "1"
os.environ["SUPRALOTTO_STAGING"] = "1"

from flask import Response, jsonify, request  # noqa: E402
from pyodide.ffi import run_sync  # noqa: E402
from workers import wsgi  # noqa: E402

from app import app  # noqa: E402


@app.get("/__migration/health")
def migration_health():
    """Read-only readiness probe; confirms the Worker can see its D1 binding."""
    try:
        env = request.environ["workers.env"]
        result = run_sync(env.DB.prepare("SELECT 1 AS ok").first())
        return jsonify({"success": True, "staging": True, "d1": bool(result)})
    except Exception as exc:
        app.logger.exception("Cloudflare staging D1 health probe failed")
        return jsonify({"success": False, "staging": True, "error": type(exc).__name__}), 503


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


Default = wsgi.entrypoint(app)
