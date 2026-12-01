"""
worksheet_manager.py

Worksheet layout (headers) for the "one spreadsheet, many worksheets"
mode (the default — see spreadsheet_manager.py). Mirrors the existing
Excel schemas (storage/*.xlsx) plus the sync-tracking columns from the
spec (Checksum, Sync Status) so Local Excel <-> Google Sheets records can
be matched by stable Record ID instead of row position.
"""

from __future__ import annotations

LOTTO_RESULTS_HEADERS = [
    "Record ID", "Game Name", "Draw Date", "Draw Time", "Winning Combination",
    "Jackpot Prize", "Number of Winners", "Source", "Date Saved", "Last Updated",
    "Status", "Notes", "Checksum", "Sync Status",
]

COLOR_GAMES_RESULTS_HEADERS = [
    "Record ID", "Platform", "Game Name", "Round ID", "Result Date", "Result Time",
    "Winning Color", "Winning Number", "Big or Small", "Odd or Even",
    "Dice 1", "Dice 2", "Dice 3", "Result Combination", "Source",
    "Date Saved", "Last Updated", "Status", "Notes", "Checksum", "Sync Status",
]

PREDICTION_HEADERS = [
    "Prediction ID", "Prediction Type", "Platform", "Game Name", "Target Draw or Round",
    "Prediction Date", "Prediction Time", "Predicted Values", "Actual Values",
    "Strategy ID", "Strategy Version", "Original Confidence Score", "Match Count",
    "Evaluation Result", "Model Version", "Date Evaluated", "Notes",
]

PATTERN_SUMMARY_HEADERS = [
    "Pattern ID", "Game Category", "Platform", "Game Name", "Pattern Type", "Pattern Value",
    "Sample Size", "Occurrence Count", "Rolling Window", "Calculated Score",
    "First Observed", "Last Observed", "Last Updated", "Model Version",
]

STRATEGY_PERFORMANCE_HEADERS = [
    "Strategy ID", "Strategy Name", "Game Category", "Platform", "Game Name", "Strategy Version",
    "Total Predictions", "Correct Predictions", "Incorrect Predictions", "Partial Matches",
    "Pending Predictions", "Rolling 10 Score", "Rolling 30 Score", "Rolling 100 Score",
    "Performance Weight", "Last Evaluated", "Status",
]

LEGACY_LOTTO_HEADERS = [
    "Legacy ID", "Original Game Name", "Original Draw Date", "Original Draw Time",
    "Original Result", "Original Source File", "Imported Date", "Migration Status",
    "New Record ID", "Notes",
]

LEGACY_COLOR_HEADERS = [
    "Legacy ID", "Original Platform", "Original Game Name", "Original Round ID",
    "Original Date", "Original Time", "Original Result", "Original Source File",
    "Imported Date", "Migration Status", "New Record ID", "Notes",
]

IMPORT_ERROR_HEADERS = [
    "Error ID", "Source File", "Worksheet", "Row Number", "Error Type", "Error Details",
    "Date Detected", "Resolution Status", "Notes",
]

MIGRATION_LOG_HEADERS = [
    "Migration ID", "Source File", "Migration Type", "Records Found", "Records Imported",
    "Duplicates Skipped", "Errors Found", "Started At", "Completed At", "Status", "Notes",
]

SYNC_LOG_HEADERS = [
    "Sync ID", "Direction", "Record Type", "Record ID", "Result", "Detail", "Synced At",
]

SETTINGS_HEADERS = ["Key", "Value", "Updated At"]

# "Color Games History" — Smart-Pick-vs-actual pattern-tracking log,
# distinct from "Color Game Results" (the raw official-result log above).
# This is the worksheet the mobile app's Save flow writes to so the
# connected spreadsheet serves as persistent memory for Pattern Tracker /
# Hot & Cold / future Intelligent Picks, matching each saved round against
# whatever Smart Pick (including the reserved streak pick) was showing at
# save time. Header order/names are load-bearing — the writer in
# color_games_sheets_storage.py builds rows positionally from this exact
# list, and existing spreadsheets are self-healed against it
# (spreadsheet_manager.ensure_worksheet_exists) if missing.
COLOR_GAMES_HISTORY_HEADERS = [
    "Record ID", "Saved At", "Game Type", "Actual Color 1", "Actual Color 2", "Actual Color 3",
    "Streak Color", "Smart Pick 1", "Smart Pick 2", "Smart Pick 3", "Match Count", "Result",
    "Strategy", "Confidence", "Sync Status", "Created At",
]

# "Create New" spreadsheet layout (spec, current). "Prediction History" and
# "Intelligent Picks" both use PREDICTION_HEADERS — they're distinguished by
# the "Prediction Type" / "Platform" columns rather than separate schemas
# (History = evaluated/past picks, Intelligent Picks = freshly generated
# ones), matching the existing memory/ prediction schema so no conversion
# is needed when syncing.
REQUIRED_WORKSHEETS: dict[str, list[str]] = {
    "Lotto Results": LOTTO_RESULTS_HEADERS,
    "Color Game Results": COLOR_GAMES_RESULTS_HEADERS,
    "Prediction History": PREDICTION_HEADERS,
    "Intelligent Picks": PREDICTION_HEADERS,
    "Pattern Summary": PATTERN_SUMMARY_HEADERS,
    "Strategy Performance": STRATEGY_PERFORMANCE_HEADERS,
    "Legacy Lotto Results": LEGACY_LOTTO_HEADERS,
    "Legacy Color Game Results": LEGACY_COLOR_HEADERS,
    "Sync Logs": SYNC_LOG_HEADERS,
    "Settings": SETTINGS_HEADERS,
    "Color Games History": COLOR_GAMES_HISTORY_HEADERS,
}

DEFAULT_SPREADSHEET_TITLE = "SupraLotto Personal Data"


def build_add_sheet_requests(missing_titles: list[str]) -> list[dict]:
    return [{"addSheet": {"properties": {"title": title}}} for title in missing_titles]


def build_format_requests(sheet_id: int, num_columns: int) -> list[dict]:
    """Freeze header row, bold header, autosize columns, basic filter."""
    return [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        {"repeatCell": {
            "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1},
            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "backgroundColor": {"red": 0.0, "green": 0.22, "blue": 0.66}, "textFormat_extra": None}},
            "fields": "userEnteredFormat.textFormat",
        }},
        {"setBasicFilter": {
            "filter": {"range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": num_columns}}
        }},
        {"autoResizeDimensions": {
            "dimensions": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": num_columns}
        }},
    ]


def build_text_format_request(sheet_id: int, column_index: int) -> dict:
    """Force a column (e.g. Record ID, Winning Combination) to plain-text so IDs/leading zeros survive."""
    return {
        "repeatCell": {
            "range": {"sheetId": sheet_id, "startColumnIndex": column_index, "endColumnIndex": column_index + 1, "startRowIndex": 1},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "TEXT"}}},
            "fields": "userEnteredFormat.numberFormat",
        }
    }


TEXT_PRESERVE_COLUMNS = ("record id", "winning combination", "round id", "prediction id", "legacy id", "error id", "migration id", "sync id", "strategy id")
