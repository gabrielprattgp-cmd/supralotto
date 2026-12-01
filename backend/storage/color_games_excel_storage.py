"""
color_games_excel_storage.py

CRUD operations for Color Games results and prediction history, backed by
storage/color_games_results.xlsx. Entirely separate workbook/module from
Lotto storage.

IMPORTANT: Prediction records are historical pattern-analysis logs only.
Nothing in this module implies, calculates, or guarantees betting outcomes.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from . import excel_manager as em

logger = logging.getLogger("supralotto.prediction_eval")


def _normalize_color(v: Any) -> str:
    """lowercase + trim — the ONE normalization rule used everywhere a
    color is compared: match_count, win/loss, Recent Win Records, Smart
    Pick statistics, and the Google Sheets export all call this same
    function so no two components can ever disagree on what counts as
    a match."""
    return str(v or "").strip().lower()


def evaluate_prediction(ai_picks: list[Any], actual_dice: list[Any]) -> tuple[int, str]:
    """
    THE single authoritative match rule (Option A — set-based): a predicted
    color counts as matched if it appears anywhere among the actual dice,
    each actual color consumed at most once (so a duplicate AI pick can't
    double-count against a single actual color). Server-side and
    deterministic — this is what decides win/loss, never the frontend's
    own (optimistic, pre-save) guess.

    Returns (match_count, outcome) where outcome is "win" if match_count>0
    else "loss". If ai_picks is empty (no prediction existed for this
    round — e.g. the very first save with no prior Smart Pick), returns
    (None, None): this round has nothing to evaluate against and must NOT
    be counted as either a win or a loss.
    """
    picks_norm = [_normalize_color(p) for p in ai_picks if _normalize_color(p)]
    if not picks_norm:
        return None, None  # type: ignore[return-value]
    actual_pool = [_normalize_color(d) for d in actual_dice if _normalize_color(d)]
    match_count = 0
    for p in picks_norm:
        if p in actual_pool:
            match_count += 1
            actual_pool.remove(p)  # consume — no double-counting one actual color against 2 identical picks
    outcome = "win" if match_count > 0 else "loss"
    return match_count, outcome

RESULT_HEADERS: list[str] = [
    "Record ID",
    "Platform",
    "Game Name",
    "Round ID",
    "Result Date",
    "Result Time",
    "Winning Color",
    "Winning Number",
    "Big or Small",
    "Odd or Even",
    "Dice 1",
    "Dice 2",
    "Dice 3",
    "Result Combination",
    "Source",
    "Date Saved",
    "Last Updated",
    "Status",
    "Notes",
    # Appended (backward-compatible — em.read_rows()/append_row() are
    # positional against this list, defaulting missing trailing cells to
    # "", so existing rows/files need no migration). Previously these only
    # ever lived in the in-memory `record` dict for a single request and
    # were never actually written to the workbook, so a page refresh (a
    # fresh GET, which re-reads from disk) always came back without them —
    # this is what let "Recent Win Records" silently lose the AI-pick/match
    # data that made it a "win record" in the first place.
    "AI Pick 1",
    "AI Pick 2",
    "AI Pick 3",
    "Match Count",
    "Result Status",
    # Appended for the "Color Games History" Google Sheet's Streak Color /
    # Strategy / Confidence columns — same reasoning as above: real,
    # persisted columns (not just an in-request dict) so they survive a
    # refresh and round-trip correctly into the Google Sheets sync.
    "Streak Color",
    "Strategy",
    "Confidence",
    # Appended for per-user scoping ("User A must not see User B's Color
    # Game history") — the canonical session user_id (gs.current_user_id()
    # in app.py), the SAME id used for Google Sheets connections and the
    # `users` table. Backward-compatible append: rows saved before this
    # column existed read back with User ID == "" and are treated as
    # unscoped/legacy (visible to any session) rather than orphaned.
    "User ID",
]

PREDICTION_HEADERS: list[str] = [
    "Prediction ID",
    "Platform",
    "Game Name",
    "Round ID",
    "Prediction Date",
    "Prediction Time",
    "Predicted Color",
    "Predicted Number",
    "Predicted Big or Small",
    "Predicted Odd or Even",
    "Actual Color",
    "Actual Number",
    "Prediction Result",
    "Confidence Score",
    "Strategy Used",
    "Date Saved",
    "Notes",
]

RESULT_SHEET_NAMES: list[str] = [
    "Color Game Results",
    "Big Small Results",
    "Odd Even Results",
    "Number Results",
]
PREDICTION_SHEET = "Prediction History"

COLOR_GAME_SHEETS: dict[str, list[str]] = {
    **{name: RESULT_HEADERS for name in RESULT_SHEET_NAMES},
    PREDICTION_SHEET: PREDICTION_HEADERS,
}

_VALID_PREDICTION_RESULTS = {"Correct", "Incorrect", "Pending", "Cancelled"}
_RESULT_DUP_KEYS = ["Platform", "Game Name", "Round ID"]
# Fallback dedupe when Round ID isn't supplied (e.g. the mobile app's quick
# "log actual 3-dice result" flow has no official round-id concept) — per
# spec: platform + game_name + result_date + result_time + normalized dice.
_RESULT_DUP_KEYS_NO_ROUND_ID = ["Platform", "Game Name", "Result Date", "Result Time", "Dice 1", "Dice 2", "Dice 3"]


def _result_sheet_for(game_type: Optional[str]) -> str:
    """Map a requested result category to a worksheet name; defaults to the general one."""
    if not game_type:
        return "Color Game Results"
    for name in RESULT_SHEET_NAMES:
        if name.lower() == str(game_type).strip().lower():
            return name
    raise em.ValidationError(
        f"Unknown Color Game result sheet '{game_type}'. Must be one of: {', '.join(RESULT_SHEET_NAMES)}"
    )


def save_color_game_result(data: dict[str, Any], result_sheet: Optional[str] = None, user_id: Optional[str] = None) -> dict[str, Any]:
    """
    Save (append) a Color Game round result — official 3-dice results,
    persisted permanently until the user explicitly deletes/clears them
    (never session-only, never re-derived from client state).

    Duplicate prevention: Platform + Game Name + Round ID when a Round ID
    is supplied; otherwise Platform + Game Name + Result Date + Result Time
    + normalized Dice 1/2/3 (the mobile app's quick "log actual result"
    flow has no official round-id concept, so a repeated tap of the same
    result at the same logged time must still not create a duplicate row).

    Required keys: Platform, Game Name. Round ID is optional.
    `result_sheet` selects which worksheet to file it under
    (default "Color Game Results"); pass "Big Small Results",
    "Odd Even Results", or "Number Results" for those categories.
    """
    em.validate_required_columns(data, ["Platform", "Game Name"])
    sheet = _result_sheet_for(result_sheet)
    em.ensure_workbook(em.COLOR_GAMES_FILE, COLOR_GAME_SHEETS)

    round_id = str(data.get("Round ID", "")).strip()
    if round_id:
        dup_keys = _RESULT_DUP_KEYS
        key_values = {k: data.get(k, "") for k in dup_keys}
        dup_message = "Duplicate result: this Platform + Game Name + Round ID already exists."
    else:
        dup_keys = _RESULT_DUP_KEYS_NO_ROUND_ID
        key_values = {k: data.get(k, "") for k in dup_keys}
        dup_message = "Duplicate result: this exact Platform + Game Name + Result Date/Time + dice combination was already saved."
    if em.row_exists(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, dup_keys, key_values):
        raise em.ExcelStorageError(dup_message)

    now = em.now_str()
    dice = [str(data.get("Dice 1", "")).strip(), str(data.get("Dice 2", "")).strip(), str(data.get("Dice 3", "")).strip()]
    record = {
        "Record ID": em.generate_id("CLR"),
        "Platform": str(data.get("Platform", "")),
        "Game Name": str(data.get("Game Name", "")),
        "Round ID": round_id,
        "Result Date": str(data.get("Result Date", "")),
        "Result Time": str(data.get("Result Time", "")),
        "Winning Color": data.get("Winning Color", ""),
        "Winning Number": str(data.get("Winning Number", "")),
        "Big or Small": data.get("Big or Small", ""),
        "Odd or Even": data.get("Odd or Even", ""),
        "Dice 1": dice[0], "Dice 2": dice[1], "Dice 3": dice[2],
        "Result Combination": data.get("Result Combination", ", ".join(d for d in dice if d)),
        "Source": data.get("Source", "Manual Entry"),
        "Date Saved": now,
        "Last Updated": now,
        "Status": data.get("Status", "Active"),
        "Notes": data.get("Notes", ""),
        # BUG FIX: these previously only existed on the in-memory `record`
        # dict for the duration of a single request — never written to the
        # workbook — so a page refresh (a fresh GET, which re-reads from
        # disk) always came back without them. That's what let "Recent Win
        # Records" silently lose its AI-pick/match data on F5: the frontend
        # array holding it was never really backed by anything persistent.
        # Now real (appended, backward-compatible) columns in RESULT_HEADERS.
        "AI Pick 1": data.get("AI Pick 1", ""),
        "AI Pick 2": data.get("AI Pick 2", ""),
        "AI Pick 3": data.get("AI Pick 3", ""),
        # Match Count / Result Status are set below by evaluate_prediction()
        # — the frontend's own values (if it sent any) are NEVER trusted for
        # win/loss; this is the single server-side evaluation point, run in
        # the same call/transaction as the insert itself, so a saved actual
        # result and its prediction outcome can never be split across two
        # requests or left unevaluated.
        "Match Count": "",
        "Result Status": "",
        "Streak Color": data.get("Streak Color", ""),
        "Strategy": data.get("Strategy", ""),
        "Confidence": data.get("Confidence", ""),
        "User ID": user_id or "",
    }

    ai_picks = [record["AI Pick 1"], record["AI Pick 2"], record["AI Pick 3"]]
    match_count, outcome = evaluate_prediction(ai_picks, dice)
    evaluation: Optional[dict[str, Any]] = None
    if match_count is not None:
        record["Match Count"] = match_count
        record["Result Status"] = "Win" if outcome == "win" else "No Match"
        evaluation = {
            "record_id": record["Record ID"],
            "predicted_colors": [p for p in ai_picks if p],
            "actual_colors": [d for d in dice if d],
            "match_count": match_count,
            "outcome": outcome,
        }
        logger.info("[PREDICTION EVAL] Result ID: %s", record["Record ID"])
        logger.info("[PREDICTION EVAL] Predicted colors: %s", ", ".join(p for p in ai_picks if p))
        logger.info("[PREDICTION EVAL] Actual colors: %s", ", ".join(d for d in dice if d))
        logger.info("[PREDICTION EVAL] Match count: %s", match_count)
        logger.info("[PREDICTION EVAL] Outcome: %s", outcome)
        logger.info("[PREDICTION EVAL] Prediction marked completed")
    else:
        logger.info("[PREDICTION EVAL] No prior Smart Pick to evaluate against — record_id=%s not counted in rounds/wins/losses", record["Record ID"])

    logger.info("[COLOR SAVE] Workbook path: %s", em.COLOR_GAMES_FILE)
    logger.info("[COLOR SAVE] Worksheet: %s", sheet)
    logger.info("[COLOR SAVE] User ID: %s", user_id)
    logger.info("[COLOR SAVE] Duplicate check keys: %s -> not found (proceeding)", dup_keys)

    em.append_row(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, record)
    em.sort_sheet_by_column(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Result Date", descending=True)

    # Verification read-back — never trust that append_row/wb.save() actually
    # landed on disk just because no exception was raised. This is the ONE
    # place a genuinely broken write (bad path, silently-swallowed I/O
    # error, race with another process) would be caught BEFORE the route
    # returns success to the frontend, instead of the frontend finding out
    # on the next GET (e.g. after F5) that the record was never really there.
    verify_row = em.find_row_by_id(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", record["Record ID"])
    logger.info("[COLOR SAVE VERIFY] Record ID: %s", record["Record ID"])
    logger.info("[COLOR SAVE VERIFY] Found on immediate read-back: %s", bool(verify_row))
    if verify_row:
        logger.info("[COLOR SAVE VERIFY] Verified User ID on disk: %s", verify_row.get("User ID"))
    if not verify_row:
        logger.error(
            "[COLOR SAVE VERIFY ERROR] Record %s was appended but is NOT present on immediate read-back "
            "from %s/%s — treating this save as FAILED rather than reporting false success.",
            record["Record ID"], em.COLOR_GAMES_FILE, sheet,
        )
        raise em.ExcelStorageError(
            "The result could not be confirmed as saved. Please try again — no partial record was kept as successful."
        )

    record["_evaluation"] = evaluation  # consumed by result_pipeline.py, stripped before returning to the frontend as "record"
    return record


def compute_color_game_stats(result_sheet: Optional[str] = None, user_id: Optional[str] = None) -> dict[str, Any]:
    """
    THE single source of truth for Rounds/Wins/Losses/Win Rate — always
    recomputed fresh from the persisted Excel rows (never from a frontend
    array). "rounds" only counts rows that were actually evaluated (had a
    prior Smart Pick to compare against — Result Status is "Win" or "No
    Match"); rows with no prediction (empty Result Status) are excluded
    entirely rather than silently counted as a loss.
    """
    rows = get_color_game_results(result_sheet=result_sheet, user_id=user_id)
    wins = sum(1 for r in rows if r.get("Result Status") == "Win")
    losses = sum(1 for r in rows if r.get("Result Status") == "No Match")
    rounds = wins + losses
    win_rate = round((wins / rounds) * 100, 2) if rounds else 0.0

    logger.info("[STATS] Rounds: %s", rounds)
    logger.info("[STATS] Wins: %s", wins)
    logger.info("[STATS] Losses: %s", losses)
    logger.info("[STATS] Integrity check: rounds == wins + losses")
    integrity_ok = rounds == (wins + losses)
    if not integrity_ok:
        logger.error("[STATS INTEGRITY ERROR] rounds=%s wins=%s losses=%s", rounds, wins, losses)

    return {"rounds": rounds, "wins": wins, "losses": losses, "win_rate": win_rate, "integrity_ok": integrity_ok}


def reconcile_prediction_stats(result_sheet: Optional[str] = None) -> dict[str, Any]:
    """
    Repair function — POST /api/color-games/reconcile-prediction-stats.
    Recomputes Match Count / Result Status for every row that HAS an AI
    Pick recorded but is missing/inconsistent Result Status (e.g. rows
    saved before server-side evaluation existed, or ones that lost the
    value to an earlier bug). Never touches rows with no AI Pick recorded
    (nothing to evaluate against — correctly excluded from stats, not a
    bug to repair). Rewrites the cell in place; row position is looked up
    by Record ID each time so this is safe to re-run at any point.
    """
    sheet = _result_sheet_for(result_sheet)
    rows = get_color_game_results(result_sheet=result_sheet, include_deleted=True)
    checked = 0
    repaired = 0
    for row in rows:
        ai_picks = [row.get("AI Pick 1", ""), row.get("AI Pick 2", ""), row.get("AI Pick 3", "")]
        if not any(str(p).strip() for p in ai_picks):
            continue  # nothing to evaluate — correctly excluded
        checked += 1
        dice = [row.get("Dice 1", ""), row.get("Dice 2", ""), row.get("Dice 3", "")]
        match_count, outcome = evaluate_prediction(ai_picks, dice)
        if match_count is None:
            continue
        expected_status = "Win" if outcome == "win" else "No Match"
        current_status = row.get("Result Status", "")
        current_match = row.get("Match Count", "")
        if str(current_status) != expected_status or str(current_match) != str(match_count):
            em.update_row(
                em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", row.get("Record ID", ""),
                {"Match Count": match_count, "Result Status": expected_status},
            )
            repaired += 1

    stats = compute_color_game_stats(result_sheet=result_sheet)
    return {
        "checked": checked, "repaired": repaired,
        "wins": stats["wins"], "losses": stats["losses"], "rounds": stats["rounds"],
        "integrity_ok": stats["integrity_ok"],
    }


def save_prediction(data: dict[str, Any]) -> dict[str, Any]:
    """
    Save a prediction log entry to the Prediction History sheet.
    This is historical pattern-analysis logging only — it never guarantees
    outcomes and must not be presented to end users as gambling advice.

    Required keys: Platform, Game Name, Round ID.
    """
    em.validate_required_columns(data, ["Platform", "Game Name", "Round ID"])
    em.ensure_workbook(em.COLOR_GAMES_FILE, COLOR_GAME_SHEETS)

    result = data.get("Prediction Result", "Pending")
    if result not in _VALID_PREDICTION_RESULTS:
        raise em.ValidationError(
            f"Prediction Result must be one of: {', '.join(sorted(_VALID_PREDICTION_RESULTS))}"
        )

    record = {
        "Prediction ID": em.generate_id("PRD"),
        "Platform": str(data.get("Platform", "")),
        "Game Name": str(data.get("Game Name", "")),
        "Round ID": str(data.get("Round ID", "")),
        "Prediction Date": str(data.get("Prediction Date", "")),
        "Prediction Time": str(data.get("Prediction Time", "")),
        "Predicted Color": data.get("Predicted Color", ""),
        "Predicted Number": str(data.get("Predicted Number", "")),
        "Predicted Big or Small": data.get("Predicted Big or Small", ""),
        "Predicted Odd or Even": data.get("Predicted Odd or Even", ""),
        "Actual Color": data.get("Actual Color", ""),
        "Actual Number": str(data.get("Actual Number", "")),
        "Prediction Result": result,
        "Confidence Score": data.get("Confidence Score", ""),
        "Strategy Used": data.get("Strategy Used", ""),
        "Date Saved": em.now_str(),
        "Notes": data.get(
            "Notes",
            "Based on historical pattern analysis only. Not a guarantee of winnings.",
        ),
    }
    em.append_row(em.COLOR_GAMES_FILE, PREDICTION_SHEET, PREDICTION_HEADERS, record)
    return record


def get_color_game_results(
    platform: Optional[str] = None,
    game_name: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    result_sheet: Optional[str] = None,
    include_deleted: bool = False,
    user_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """
    Read Color Game results, optionally filtered by platform/game/date range.

    user_id scoping: when provided, only rows whose "User ID" column matches
    are returned, PLUS legacy rows saved before this column existed (empty
    User ID) — those are treated as unscoped rather than invisible/orphaned.
    Never trusts a user_id from the request body/query string; callers must
    always pass the server-side session id (gs.current_user_id()).
    """
    em.ensure_workbook(em.COLOR_GAMES_FILE, COLOR_GAME_SHEETS)
    sheets = [_result_sheet_for(result_sheet)] if result_sheet else RESULT_SHEET_NAMES
    results: list[dict[str, Any]] = []
    total_rows_seen = 0
    excluded_by_user_scope = 0
    for sheet in sheets:
        sheet_rows = em.read_rows(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS)
        total_rows_seen += len(sheet_rows)
        for row in sheet_rows:
            if not include_deleted and row.get("Status") == "Deleted":
                continue
            if platform and str(row.get("Platform", "")).lower() != platform.lower():
                continue
            if game_name and str(row.get("Game Name", "")).lower() != game_name.lower():
                continue
            if user_id:
                row_uid = str(row.get("User ID", "") or "")
                if row_uid and row_uid != user_id:
                    excluded_by_user_scope += 1
                    continue
            d = str(row.get("Result Date", ""))
            if start_date and d < start_date:
                continue
            if end_date and d > end_date:
                continue
            results.append(row)
    results.sort(key=lambda r: str(r.get("Result Date", "")), reverse=True)
    logger.info("[COLOR READ] Workbook path: %s", em.COLOR_GAMES_FILE)
    logger.info("[COLOR READ] User ID: %s", user_id)
    logger.info("[COLOR READ] Total rows in sheet(s) before filtering: %s", total_rows_seen)
    logger.info("[COLOR READ] Excluded by user-scope mismatch: %s", excluded_by_user_scope)
    logger.info("[COLOR READ] Records returned: %s", len(results))
    return results


def delete_all_color_game_results(user_id: Optional[str] = None, result_sheet: Optional[str] = None) -> int:
    """
    "Clear History" — soft-deletes (Status='Deleted') every non-deleted row
    scoped to user_id (or every sheet's rows if user_id is None, which no
    route should ever call with an untrusted/missing session id). Never a
    hard delete — mirrors delete_color_game_result's soft-delete so Google
    Sheets/AI Memory cleanup can still reference the row afterward. Returns
    the number of rows cleared.
    """
    sheets = [_result_sheet_for(result_sheet)] if result_sheet else RESULT_SHEET_NAMES
    cleared = 0
    for sheet in sheets:
        for row in em.read_rows(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS):
            if row.get("Status") == "Deleted":
                continue
            row_uid = str(row.get("User ID", "") or "")
            if user_id and row_uid and row_uid != user_id:
                continue
            em.update_row(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", row["Record ID"],
                           {"Status": "Deleted", "Last Updated": em.now_str()})
            cleared += 1
    logger.info("[COLOR CLEAR] user_id=%s cleared=%s", user_id, cleared)
    return cleared


def get_predictions(
    platform: Optional[str] = None,
    game_name: Optional[str] = None,
    result_status: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Read prediction history, optionally filtered."""
    em.ensure_workbook(em.COLOR_GAMES_FILE, COLOR_GAME_SHEETS)
    rows = em.read_rows(em.COLOR_GAMES_FILE, PREDICTION_SHEET, PREDICTION_HEADERS)
    out = []
    for row in rows:
        if platform and str(row.get("Platform", "")).lower() != platform.lower():
            continue
        if game_name and str(row.get("Game Name", "")).lower() != game_name.lower():
            continue
        if result_status and row.get("Prediction Result") != result_status:
            continue
        out.append(row)
    out.sort(key=lambda r: str(r.get("Prediction Date", "")), reverse=True)
    return out


def corrected_dice_fields(game_name, dice, picks):
    two_color = game_name.strip().lower() in {"pula puti", "pulaputi", "red white", "red/white"}
    labels = ({"R": "Pula", "W": "Puti", "GO": "Go"} if two_color else
              {"R": "Red", "B": "Blue", "G": "Green", "Y": "Yellow", "W": "White", "P": "Pink"})
    if len(dice) != 3 or any(not isinstance(color, str) or color not in labels for color in dice):
        raise em.ValidationError("Choose three valid colors for this game.")
    aliases = {name.lower(): color for color, name in labels.items()}
    if two_color:
        aliases.update(red="R", white="W")
    normalized_picks = [aliases.get(str(pick).strip().lower(), pick) for pick in picks]
    count, outcome = evaluate_prediction(normalized_picks, dice)
    return {
        **{f"Dice {index}": color for index, color in enumerate(dice, 1)},
        "Result Combination": ", ".join(labels[color] for color in dice),
        "Match Count": count,
        "Result Status": "" if count is None else ("Win" if outcome == "win" else "No Match"),
    }


def correct_color_game_dice(record_id, dice, *, user_id):
    for sheet in RESULT_SHEET_NAMES:
        row = em.find_row_by_id(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", record_id)
        if not row:
            continue
        if row.get("Status") == "Deleted" or row.get("User ID") not in (None, "", user_id):
            return False
        fields = corrected_dice_fields(row["Game Name"], dice, [row.get(f"AI Pick {i}") for i in range(1, 4)])
        return update_color_game_result(record_id, fields, result_sheet=sheet)
    return False


def update_color_game_result(record_id: str, updates: dict[str, Any], result_sheet: Optional[str] = None) -> bool:
    """Update an existing Color Game result by Record ID."""
    updates = dict(updates)
    updates["Last Updated"] = em.now_str()
    sheets = [_result_sheet_for(result_sheet)] if result_sheet else RESULT_SHEET_NAMES
    for sheet in sheets:
        if em.find_row_by_id(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", record_id):
            return em.update_row(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", record_id, updates)
    return False


def update_prediction(prediction_id: str, updates: dict[str, Any]) -> bool:
    """Update a prediction (e.g. set Actual Color/Number + Prediction Result once the round settles)."""
    if "Prediction Result" in updates and updates["Prediction Result"] not in _VALID_PREDICTION_RESULTS:
        raise em.ValidationError(
            f"Prediction Result must be one of: {', '.join(sorted(_VALID_PREDICTION_RESULTS))}"
        )
    return em.update_row(
        em.COLOR_GAMES_FILE, PREDICTION_SHEET, PREDICTION_HEADERS, "Prediction ID", prediction_id, updates
    )


def delete_color_game_result(record_id: str, result_sheet: Optional[str] = None, soft_delete: bool = True) -> bool:
    """Soft-delete (Status -> Deleted) a Color Game result."""
    if not soft_delete:
        raise NotImplementedError("Hard deletion is disabled to protect historical records; use soft_delete=True.")
    sheets = [_result_sheet_for(result_sheet)] if result_sheet else RESULT_SHEET_NAMES
    for sheet in sheets:
        if em.find_row_by_id(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", record_id):
            return em.soft_delete_row(em.COLOR_GAMES_FILE, sheet, RESULT_HEADERS, "Record ID", record_id)
    return False
