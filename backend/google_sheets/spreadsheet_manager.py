"""
spreadsheet_manager.py

Creates or connects the CONNECTED USER'S OWN Google Spreadsheet — always
using that user's OAuth credentials (sheets_client.get_sheets_service),
never a service account, never a hard-coded/shared spreadsheet ID.

Implements the "One Spreadsheet with Multiple Worksheets" mode (the
default, per spec). Three-Separate-Spreadsheets mode is left as a
documented known limitation for a follow-up phase — see
README_GOOGLE_SHEETS.md.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from googleapiclient.errors import HttpError

logger = logging.getLogger("supralotto.google_connect")

from . import db
from .sheets_client import get_sheets_service, with_retry
from .worksheet_manager import (
    REQUIRED_WORKSHEETS, DEFAULT_SPREADSHEET_TITLE, build_add_sheet_requests,
    build_format_requests, build_text_format_request, TEXT_PRESERVE_COLUMNS,
)

SPREADSHEET_URL_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_-]+)")


class SpreadsheetError(Exception):
    pass


def extract_spreadsheet_id(url_or_id: str) -> str:
    m = SPREADSHEET_URL_RE.search(url_or_id)
    if m:
        return m.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,60}", url_or_id.strip()):
        return url_or_id.strip()
    raise SpreadsheetError(
        "That doesn't look like a valid Google Sheets URL or ID. Paste the full link from your browser's "
        "address bar, e.g. https://docs.google.com/spreadsheets/d/XXXXXXXX/edit"
    )


def _apply_headers_and_formatting(service, spreadsheet_id: str, sheet_titles_to_ids: dict[str, int]) -> None:
    # 1) Write header rows in one batch call.
    data = []
    for title, headers in REQUIRED_WORKSHEETS.items():
        if title in sheet_titles_to_ids:
            data.append({"range": f"'{title}'!A1", "values": [headers]})
    if data:
        with_retry(lambda: service.spreadsheets().values().batchUpdate(
            spreadsheetId=spreadsheet_id, body={"valueInputOption": "RAW", "data": data}
        ).execute())

    # 2) Formatting (freeze/bold/filter/autosize) + text-preserving columns, one batchUpdate.
    requests: list[dict] = []
    for title, headers in REQUIRED_WORKSHEETS.items():
        sheet_id = sheet_titles_to_ids.get(title)
        if sheet_id is None:
            continue
        requests.extend(build_format_requests(sheet_id, len(headers)))
        for idx, h in enumerate(headers):
            if h.lower() in TEXT_PRESERVE_COLUMNS:
                requests.append(build_text_format_request(sheet_id, idx))
    if requests:
        with_retry(lambda: service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id, body={"requests": requests}
        ).execute())


def create_user_spreadsheet(user_id: str, title: str = DEFAULT_SPREADSHEET_TITLE) -> dict[str, Any]:
    """Create a brand-new spreadsheet, owned by the connected user, with all required worksheets."""
    service = get_sheets_service(user_id)

    body = {
        "properties": {"title": title},
        "sheets": [{"properties": {"title": t}} for t in REQUIRED_WORKSHEETS.keys()],
    }
    result = with_retry(lambda: service.spreadsheets().create(body=body, fields="spreadsheetId,spreadsheetUrl,sheets.properties").execute())

    spreadsheet_id = result["spreadsheetId"]
    spreadsheet_url = result["spreadsheetUrl"]
    sheet_titles_to_ids = {s["properties"]["title"]: s["properties"]["sheetId"] for s in result.get("sheets", [])}

    _apply_headers_and_formatting(service, spreadsheet_id, sheet_titles_to_ids)

    account = db.get_google_connection(user_id) or {}
    saved = db.save_user_spreadsheet(
        user_id, "single", spreadsheet_id, title, spreadsheet_url, owner_email=account.get("google_email"),
    )
    db.update_storage_settings(user_id, single_spreadsheet_id=spreadsheet_id, spreadsheet_mode="one_spreadsheet")
    logger.info("[GOOGLE CONNECT] Saved connection row ID: %s", saved.get("record_id"))
    logger.info("[GOOGLE CONNECT] Commit completed")
    _reloaded = db.get_user_spreadsheet(user_id, "single")
    logger.info("[GOOGLE CONNECT] Reloaded connection found: %s", bool(_reloaded))
    logger.info("[GOOGLE CONNECT] Spreadsheet ID: %s", _reloaded.get("spreadsheet_id") if _reloaded else None)
    return saved


def connect_existing_spreadsheet(user_id: str, url_or_id: str, create_missing: bool = False) -> dict[str, Any]:
    """
    Connect to a spreadsheet the user already owns/can edit. If required
    worksheets are missing, returns them for confirmation unless
    create_missing=True (never silently creates or overwrites anything).
    """
    spreadsheet_id = extract_spreadsheet_id(url_or_id)
    service = get_sheets_service(user_id)

    try:
        meta = with_retry(lambda: service.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="properties.title,sheets.properties,spreadsheetUrl").execute())
    except HttpError as exc:
        status = getattr(exc, "status_code", None) or (exc.resp.status if hasattr(exc, "resp") else None)
        if status == 404:
            raise SpreadsheetError("Spreadsheet not found. Check the URL and try again.") from exc
        if status == 403:
            raise SpreadsheetError("You don't have edit permission on that spreadsheet with the connected Google account.") from exc
        raise SpreadsheetError(f"Could not open that spreadsheet: {exc}") from exc

    existing_titles = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}
    missing = [t for t in REQUIRED_WORKSHEETS if t not in existing_titles]

    if missing and not create_missing:
        return {
            "needs_confirmation": True,
            "missing_worksheets": missing,
            "spreadsheet_id": spreadsheet_id,
            "spreadsheet_name": meta["properties"]["title"],
        }

    if missing:
        add_requests = build_add_sheet_requests(missing)
        add_result = with_retry(lambda: service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id, body={"requests": add_requests}
        ).execute())
        for reply in add_result.get("replies", []):
            props = reply.get("addSheet", {}).get("properties")
            if props:
                existing_titles[props["title"]] = props["sheetId"]
        _apply_headers_and_formatting(service, spreadsheet_id, {t: existing_titles[t] for t in missing})

    account = db.get_google_connection(user_id) or {}
    saved = db.save_user_spreadsheet(
        user_id, "single", spreadsheet_id, meta["properties"]["title"], meta.get("spreadsheetUrl", ""),
        owner_email=account.get("google_email"),
    )
    db.update_storage_settings(user_id, single_spreadsheet_id=spreadsheet_id, spreadsheet_mode="one_spreadsheet")
    logger.info("[GOOGLE CONNECT] Saved connection row ID: %s", saved.get("record_id"))
    logger.info("[GOOGLE CONNECT] Commit completed")
    _reloaded = db.get_user_spreadsheet(user_id, "single")
    logger.info("[GOOGLE CONNECT] Reloaded connection found: %s", bool(_reloaded))
    logger.info("[GOOGLE CONNECT] Spreadsheet ID: %s", _reloaded.get("spreadsheet_id") if _reloaded else None)
    return saved


def validate_spreadsheet_connection(user_id: str) -> dict[str, Any]:
    """Re-check access, required worksheets, and write permission for the currently connected spreadsheet."""
    record = db.get_user_spreadsheet(user_id, "single")
    if not record:
        return {"valid": False, "reason": "No spreadsheet connected."}

    service = get_sheets_service(user_id)
    try:
        meta = with_retry(lambda: service.spreadsheets().get(spreadsheetId=record["spreadsheet_id"], fields="properties.title,sheets.properties").execute())
    except HttpError as exc:
        return {"valid": False, "reason": f"Could not access spreadsheet: {exc}"}

    existing_titles = {s["properties"]["title"] for s in meta.get("sheets", [])}
    missing = [t for t in REQUIRED_WORKSHEETS if t not in existing_titles]

    write_ok = True
    write_error = None
    try:
        with_retry(lambda: service.spreadsheets().values().update(
            spreadsheetId=record["spreadsheet_id"], range="'Settings'!A1",
            valueInputOption="RAW", body={"values": [["Key"]]},
        ).execute())
    except HttpError as exc:
        write_ok = False
        write_error = str(exc)

    db.mark_spreadsheet_validated(
        user_id, "connected" if (write_ok and not missing) else "validation_failed", spreadsheet_type="single"
    )

    return {
        "valid": write_ok and not missing,
        "missing_worksheets": missing,
        "write_permission": write_ok,
        "write_error": write_error,
        "spreadsheet_name": meta["properties"]["title"],
    }


def ensure_worksheet_exists(user_id: str, spreadsheet_id: str, title: str, headers: list[str]) -> None:
    """
    Self-healing check used right before any write to a specific worksheet
    (currently: 'Color Games History'). Spreadsheets connected before a
    worksheet was added to REQUIRED_WORKSHEETS — or "Connect Existing"
    spreadsheets the user set up before this feature existed — won't have
    it yet, and requiring the user to re-run "Validate"/re-connect first
    is exactly the kind of silent gap that left the sheet empty. Creates
    the worksheet (with header row + formatting) on demand if missing;
    a no-op, single read call if it already exists.
    """
    service = get_sheets_service(user_id)
    meta = with_retry(lambda: service.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets.properties"
    ).execute())
    existing = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}
    if title in existing:
        return
    add_result = with_retry(lambda: service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id, body={"requests": build_add_sheet_requests([title])}
    ).execute())
    sheet_id = None
    for reply in add_result.get("replies", []):
        props = reply.get("addSheet", {}).get("properties")
        if props and props["title"] == title:
            sheet_id = props["sheetId"]
    with_retry(lambda: service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id, range=f"'{title}'!A1",
        valueInputOption="RAW", body={"values": [headers]},
    ).execute())
    if sheet_id is not None:
        with_retry(lambda: service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id, body={"requests": build_format_requests(sheet_id, len(headers))}
        ).execute())


def ensure_user_spreadsheet(user_id: str) -> dict[str, Any]:
    """
    THE single entry point for automatic spreadsheet setup — called right
    after a successful OAuth connect (see oauth_manager.handle_google_oauth_
    callback) so a normal user NEVER sees "Create New" / "Use Existing".

    Behavior (per spec):
      - If PostgreSQL already has a spreadsheet_id for this user: verify
        access + required worksheets, auto-repair anything missing, mark
        validated, return it. Never creates a second spreadsheet.
      - If Google says that spreadsheet no longer exists (deleted from
        Drive) or the connected account can no longer access it: transparently
        create a brand-new replacement and update PostgreSQL — the user is
        never asked, never sees an error, sync just continues.
      - If PostgreSQL has no spreadsheet_id at all yet: create one
        (DEFAULT_SPREADSHEET_TITLE = "SupraLotto Personal Data"), with every
        required worksheet, header row, and formatting applied.
      - Storage mode is forced to "hybrid" for normal users at this point —
        Advanced/Admin-only flows may change it later via the existing
        update_storage_settings() call (unchanged, still available to admin
        routes).

    Never raises for "no spreadsheet found" conditions — those are exactly
    what this function exists to fix. Only re-raises if Google Sheets is
    genuinely unreachable for a reason repair can't solve (e.g. underlying
    OAuth token itself was revoked — that surfaces as an HttpError 401/403
    at the get_sheets_service() call, and the caller (oauth_manager) already
    treats that as a normal "try again on next sync" background failure,
    never blocking the OAuth callback response itself).
    """
    existing = db.get_user_spreadsheet(user_id, "single")

    if existing and existing.get("spreadsheet_id"):
        spreadsheet_id = existing["spreadsheet_id"]
        try:
            service = get_sheets_service(user_id)
            meta = with_retry(lambda: service.spreadsheets().get(
                spreadsheetId=spreadsheet_id, fields="properties.title,sheets.properties,spreadsheetUrl"
            ).execute())
        except HttpError as exc:
            status = getattr(exc, "status_code", None) or (exc.resp.status if hasattr(exc, "resp") else None)
            if status == 404:
                # Deleted from Drive — transparently replace it, per spec.
                logger.warning("[SPREADSHEET AUTO-HEAL] spreadsheet_id=%s not found (404) for user_id=%s — creating replacement.", spreadsheet_id, user_id)
                return create_user_spreadsheet(user_id)
            if status == 403:
                # Permission genuinely revoked — this is the ONLY case the
                # frontend should ever show "Reconnect Google" for. Record it
                # so /api/google/status can distinguish this from a healthy
                # connection instead of silently retrying forever.
                logger.error("[SPREADSHEET PERMISSION LOST] user_id=%s spreadsheet_id=%s", user_id, spreadsheet_id)
                db.mark_connection_error(user_id, "Spreadsheet access was revoked.", status="reconnect_required")
                return {"error": "permission_lost", "spreadsheet_id": spreadsheet_id}
            logger.error("[SPREADSHEET AUTO-HEAL ERROR] user_id=%s error=%s", user_id, exc)
            return existing  # transient error — keep using the known spreadsheet_id, don't block on it

        existing_titles = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}
        missing = [t for t in REQUIRED_WORKSHEETS if t not in existing_titles]
        if missing:
            logger.info("[SPREADSHEET AUTO-REPAIR] user_id=%s missing_worksheets=%s — repairing.", user_id, missing)
            add_requests = build_add_sheet_requests(missing)
            add_result = with_retry(lambda: service.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id, body={"requests": add_requests}
            ).execute())
            for reply in add_result.get("replies", []):
                props = reply.get("addSheet", {}).get("properties")
                if props:
                    existing_titles[props["title"]] = props["sheetId"]
            _apply_headers_and_formatting(service, spreadsheet_id, {t: existing_titles[t] for t in missing})

        db.mark_spreadsheet_validated(user_id, "connected", spreadsheet_type="single")
        db.update_storage_settings(user_id, storage_mode="hybrid")
        logger.info("[SPREADSHEET RECONNECT] user_id=%s spreadsheet_id=%s reconnected automatically, %s worksheet(s) repaired",
                     user_id, spreadsheet_id, len(missing))
        return db.get_user_spreadsheet(user_id, "single")

    # No spreadsheet on file at all — first-ever connect. Create it silently.
    logger.info("[SPREADSHEET AUTO-CREATE] user_id=%s has no spreadsheet on file — creating '%s' automatically.",
                user_id, DEFAULT_SPREADSHEET_TITLE)
    created = create_user_spreadsheet(user_id)
    db.update_storage_settings(user_id, storage_mode="hybrid")
    return created


def disconnect_spreadsheet(user_id: str) -> dict[str, Any]:
    """Remove the local link to this user's spreadsheet. The actual Google Sheet is NEVER deleted."""
    removed = db.disconnect_user_spreadsheet(user_id, "single")
    db.update_storage_settings(user_id, single_spreadsheet_id=None)
    return {"disconnected": removed}
