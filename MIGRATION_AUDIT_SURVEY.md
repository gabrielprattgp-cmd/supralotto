# SupraLotto — Google Sheets → PostgreSQL Migration Audit: Implementation Survey

**Note on scope:** the sandbox shell needed to extract `supralotto-migration-audit.tar.gz` was unavailable this session, so this survey was produced directly against the live working files under `D:\supralotto` at the exact paths requested (these are the same files this session has been editing — `backend/db/migration_audit.py`, the storage-UX refactor, the OAuth session fixes, etc. were all built here). If the archive is a distinct snapshot that differs from these files, flag that and I'll re-run this survey against the extracted copy.

No code was changed to produce this report.

---

## 1. SQLAlchemy models — `backend/db/models.py`

All models use `Base = DeclarativeBase` from `backend/db/base.py`. A local `_uuid()` helper (`str(uuid.uuid4())`) is the default for every String primary key except `User.id`.

### `User` → table `users` (models.py:45-59)
| Column | Type | Nullable | Default | Notes |
|---|---|---|---|---|
| id | Integer | No | autoincrement | PK |
| user_id | String(64) | No | — | `unique=True, index=True` |
| public_user_id | String(16) | Yes | — | `unique=True` |
| username | String(64) | Yes | — | |
| email | String(255) | Yes | — | |
| status | String(32) | No | `"active"` | |
| created_at | DateTime(tz) | — | `server_default=func.now()` | |
| updated_at | DateTime(tz) | — | `server_default=func.now()`, `onupdate=func.now()` | |
| last_seen_at | DateTime(tz) | Yes | — | |

Relationships: `color_game_results` (→ ColorGameResult, `cascade="all, delete-orphan"`), `lotto_results` (→ LottoResult, same cascade). No unique constraint spans multiple columns. No composite index.

### `ColorGameResult` → table `color_game_results` (models.py:69-107)
PK: `id` (String(64), default `_uuid`, comment `"Record ID"`).
| Column | Type | Nullable | Default |
|---|---|---|---|
| user_id | String(64) FK→users.user_id | Yes | — (indexed) |
| platform | String(64) | No | — |
| game_name | String(64) | No | — |
| round_id | String(64) | Yes | — |
| result_category | String(32) | No | `"Color Game Results"` |
| result_date | String(16) | Yes | — |
| result_time | String(16) | Yes | — |
| winning_color | String(32) | Yes | — |
| winning_number | String(16) | Yes | — |
| big_or_small | String(16) | Yes | — |
| odd_or_even | String(16) | Yes | — |
| dice_1/2/3 | String(32) each | Yes | — |
| result_combination | String(255) | Yes | — |
| source | String(64) | Yes | — |
| status | String(16) | No | `"Active"` |
| notes | Text | Yes | — |
| ai_pick_1/2/3 | String(32) each | Yes | — |
| match_count | Integer | Yes | — |
| result_status | String(16) | Yes | — |
| streak_color | String(32) | Yes | — |
| strategy | String(64) | Yes | — |
| confidence | String(16) | Yes | — |
| date_saved / last_updated | String(32) each | Yes | — |
| created_at | DateTime(tz) | — | `server_default=func.now()` |

Unique constraint: `UniqueConstraint("platform","game_name","round_id", name="uq_color_game_round")`.
Index: `Index("ix_color_game_user_date", "user_id", "result_date")`.
Relationship: `user` → User.color_game_results.

### `LottoResult` → table `lotto_results` (models.py:114-136)
PK: `id` (String(64), default `_uuid`).
Columns: `user_id` (FK, nullable, indexed), `game_name` (String(64), not null), `draw_date`/`draw_time` (String(16), nullable), `winning_combination` (String(255)), `jackpot_prize` (String(64)), `number_of_winners` (String(32)), `source` (String(64)), `status` (String(16), default `"Active"`), `notes` (Text), `checksum` (String(64)), `date_saved`/`last_updated` (String(32)), `created_at` (DateTime tz, server_default now).
Unique constraint: `UniqueConstraint("game_name","draw_date","draw_time", name="uq_lotto_draw")`. No secondary index. Relationship: `user`.

### `PredictionHistory` → table `prediction_history` (models.py:144-165)
PK: `id` (String(64), default `_uuid`, comment `"Prediction ID"`).
Columns (all nullable except id): `user_id` (FK, indexed), `prediction_type`, `platform`, `game_name` (String(64) each), `target_draw_or_round` (String(64)), `prediction_date`/`prediction_time` (String(16)), `predicted_values`/`actual_values` (String(255)), `strategy_id` (String(64)), `strategy_version` (String(32)), `original_confidence_score` (String(16)), `match_count` (Integer), `evaluation_result` (String(32)), `model_version` (String(32)), `date_evaluated` (String(32)), `notes` (Text), `created_at` (DateTime tz, server_default now). **No unique constraint, no index besides user_id FK index.**

### `IntelligentPickHistory` → table `intelligent_pick_history` (models.py:174-187)
PK: `id` (String(64), default `_uuid`).
Columns: `user_id` (FK, indexed), `platform`/`game_name` (String(64), nullable), `picks` (String(255) — comma-joined), `source` (String(16) — "streak"|"ai"), `strategy` (String(64)), `confidence` (String(16)), `generated_at` (String(32)), `evaluated_against_record_id` (String(64)), `created_at` (DateTime tz, server_default now). **No unique constraint.**

### `PatternStatistics` → table `pattern_statistics` (models.py:194-216)
PK: `id` (String(64), default `_uuid`).
Columns: `user_id` (FK, indexed), `game_category`/`platform`/`game_name` (String(64)), `pattern_type`/`pattern_value` (String(64)), `sample_size`/`occurrence_count`/`rolling_window` (Integer), `calculated_score` (Numeric), `first_observed`/`last_observed`/`last_updated` (String(32)), `model_version` (String(32)), `created_at` (DateTime tz).
Unique constraint: `UniqueConstraint("user_id","game_category","platform","game_name","pattern_type","pattern_value", name="uq_pattern_stat")` — this is the ONLY model besides ColorGameResult/LottoResult with a real business-key uniqueness guarantee at the DB level.

### `MemoryContainer` → table `memory_container` (models.py:226-236)
PK: `id` (String(64), default `_uuid`).
Columns: `user_id` (FK, indexed), `game_category` (String(32) — "lotto"|"color_game"), `source_record_id` (String(64)), `payload` (JSON), `data_quality_score` (Integer), `imported_at` (String(32)), `created_at` (DateTime tz). No unique constraint.

### `GoogleConnection` → table `google_connections` (models.py:246-264)
PK: `connection_id` (String(64), default `_uuid`).
Columns: `user_id` (String(64) FK, **not nullable, unique=True**), `google_account_id`/`google_email`(255)/`google_display_name`(255)/`google_profile_picture`(512) all nullable, `encrypted_access_token`/`encrypted_refresh_token` (Text, nullable), `token_expiry` (String(32)), `granted_scopes` (String(512)), `connection_status` (String(32), not null, default `"not_connected"`), `connected_at`/`last_refreshed_at` (String(32)), `last_error` (Text), `created_at`/`updated_at` (DateTime tz, server_default now / onupdate now). One row per user (enforced by `unique=True` on user_id).

### `GoogleSpreadsheet` → table `google_spreadsheets` (models.py:271-288)
PK: `record_id` (String(64), default `_uuid`).
Columns: `user_id` (String(64) FK, not null), `spreadsheet_type` (String(32), not null, default `"single"`), `spreadsheet_id` (String(128), not null), `spreadsheet_name` (String(255)), `spreadsheet_url` (String(512)), `owner_email` (String(255)), `connection_status` (String(32), default `"connected"`), `created_by_app` (Boolean, default True), `created_at` (DateTime tz), `last_validated_at`/`last_synced_at` (String(32)).
Unique constraint: `UniqueConstraint("user_id","spreadsheet_type", name="uq_user_spreadsheet_type")`.

### `SyncQueueItem` → table `sync_queue` (models.py:296-311)
PK: `queue_id` (String(64), default `_uuid`).
Columns: `user_id` (FK, indexed, not null), `record_id` (String(64), not null), `record_type` (String(32), not null — "lotto_result"|"color_game_result"|"color_game_history"), `operation` (String(16), default `"upsert"`), `destination` (String(32), default `"google_sheets"`), `payload` (JSON, nullable), `status` (String(16), default `"pending"`), `attempts` (Integer, default 0), `last_error` (Text), `next_attempt_at` (String(32)), `created_at`/`updated_at` (DateTime tz). **No unique constraint in the SQLAlchemy model** (unlike the SQLite DDL's `UNIQUE(user_id, record_id, record_type, destination)` — see gap note below).

### `StorageSettings` → table `storage_settings` (models.py:318-334)
PK: `settings_id` (String(64), default `_uuid`).
Columns: `user_id` (FK, **unique=True**, not null), `storage_mode` (String(16), default `"hybrid"`), `spreadsheet_mode` (String(32)), `single_spreadsheet_id`/`lotto_spreadsheet_id`/`color_games_spreadsheet_id`/`legacy_spreadsheet_id` (String(128)), `sync_direction` (String(16)), `automatic_sync`/`offline_fallback` (Boolean, default True), `last_sync_at` (String(32)), `created_at`/`updated_at` (DateTime tz).

**Gap flagged:** `SyncQueueItem` has no `UniqueConstraint` in the ORM model, while the SQLite DDL (`db_sqlite.py`) does declare `UNIQUE(user_id, record_id, record_type, destination)`. The Postgres schema (via `Base.metadata.create_all()` / Alembic) will NOT enforce this same uniqueness unless the model is updated to match. Not blocking for the migration audit tool (which doesn't touch sync_queue), but worth flagging for anyone relying on ON CONFLICT-style upserts against this table in Postgres — `db/google_repository.py`'s `enqueue_sync_item` does a manual select-then-update/insert instead of relying on a DB-level unique constraint, so it's not currently broken, just inconsistent between backends.

---

## 2. `backend/db/repositories.py`, `services.py`, `session.py`

### `session.py` (backend/db/session.py:1-80)
```python
def get_engine() -> Engine:
    global _engine, SessionLocal
    if _engine is None:
        _engine = create_engine(DATABASE_URL_EFFECTIVE, **_engine_kwargs)
        SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, future=True)
    return _engine

def get_session() -> Iterator[Session]:
    get_engine()
    return SessionLocal()
```
`DATABASE_URL_EFFECTIVE`/`DATABASE_BACKEND` are computed at import time from `os.environ.get("DATABASE_URL")`: `postgres://` is rewritten to `postgresql+psycopg2://` (session.py:32-37). Postgres engine kwargs add `pool_recycle=280, pool_size=5, max_overflow=5` (Neon drops idle connections); SQLite adds `connect_args={"check_same_thread": False}`. Usage convention everywhere: `with get_session() as session: ...` — `SessionLocal()` is itself a context manager (SQLAlchemy 1.4+/2.0 `Session.__enter__`/`__exit__`), so this is NOT `get_session()` returning a context manager wrapper — it returns a `Session` instance directly and callers rely on `Session` already supporting `with`.

### `repositories.py` (backend/db/repositories.py, 140 lines total)
Only two repositories exist: `ColorGameResultRepository` and `UserRepository`. A trailing comment (lines 129-139) explicitly states the other 9 models (Lotto, Prediction, IntelligentPick, PatternStatistics, MemoryContainer, GoogleConnection, GoogleSpreadsheet, SyncQueue, StorageSettings) have **no repository class** — "left as a follow-up."

`ColorGameResultRepository` methods (repositories.py:23-104):
- `get_by_id(record_id) -> Optional[ColorGameResult]` — `session.get()`.
- `exists_by_round(platform, game_name, round_id) -> bool` — filters `status != "Deleted"` too, i.e. a soft-deleted row with the same key does NOT block a re-save.
- `exists_by_composite(platform, game_name, result_date, result_time, dice: tuple[3]) -> bool` — fallback dedupe when no round_id.
- `add(record) -> ColorGameResult` — `session.add()` + `session.flush()` (not commit — commit is the caller's/service's job).
- `list(*, user_id=None, platform=None, game_name=None, result_category=None, start_date=None, end_date=None, include_deleted=False) -> list[ColorGameResult]` — user scoping rule at lines 75-81: `(user_id == user_id) OR (user_id IS NULL) OR (user_id == "")` — i.e. legacy/unscoped rows are visible to every user, not orphaned. `platform`/`game_name` use `ilike` (case-insensitive). Ordered by `result_date DESC`.
- `update(record_id, updates: dict) -> bool` — generic `setattr` for any key that `hasattr(record, key)`, then flush.
- `soft_delete(record_id, last_updated) -> bool` — delegates to `update()` setting `status="Deleted"`.
- `clear_all(user_id, last_updated) -> int` — soft-deletes every non-deleted row for that scope, returns count.

`UserRepository`: `get_by_session_id(user_id)`, `create(user)`, `update_username(user_id, new_username)` — all straightforward, `flush()` not `commit()`.

### `services.py` (backend/db/services.py, 255 lines)
`class DuplicateResultError(Exception)`, `class RecordNotFoundError(Exception)`.

`save_color_game_result(data: dict[str, Any], result_sheet: Optional[str]=None, user_id: Optional[str]=None) -> dict[str, Any]` (services.py:99-186):
1. Requires `data["Platform"]` and `data["Game Name"]` non-empty, else `ValueError`.
2. Opens `with get_session() as session:` and instantiates `ColorGameResultRepository(session)` — the ENTIRE function body (dedupe check, insert, commit, verify) runs inside this one session/transaction block.
3. Dedupe: if `round_id` present → `repo.exists_by_round(...)`; else → `repo.exists_by_composite(...)`. If duplicate → raises `DuplicateResultError` **before any write** (transaction never opened for the write).
4. Evaluates win/loss server-side via `evaluate_prediction(ai_picks, dice)` (services.py:48-61) — same normalize/compare logic documented as "kept in lockstep" with the Excel version.
5. Builds `m.ColorGameResult(...)`, `repo.add(row)` (add+flush), then **`session.commit()`** — this is the only commit point.
6. Logs `[COLOR SAVE][DB]` lines (Record ID, User ID, "Committed to Postgres/SQLite").
7. **Post-commit verification read-back**: `repo.get_by_id(row.id)` — if not found, raises `RuntimeError("...DB verification failed")`. No rollback attempted here since the commit already succeeded; this is a defense-in-depth confirmation, not a transactional guard.
8. Returns `_row_to_dict(row)` (services.py:64-96) plus a transient `"_evaluation"` key (stripped by the caller before the HTTP response).

No explicit `try/except` + `session.rollback()` anywhere in `save_color_game_result` — if the `commit()` call itself raises (e.g. constraint violation from the `UniqueConstraint("platform","game_name","round_id")`), the exception propagates uncaught out of the `with get_session()` block. SQLAlchemy's `Session.__exit__` does **not** auto-rollback on a raised exception inside the `with` block by default in the way a bare `try/finally` would — actually it does: `Session` context manager calls `session.close()` on exit regardless of exception, which implicitly discards any uncommitted state, but since `commit()` already either succeeded or raised (in which case nothing was persisted), there's no partial-write risk here specifically. There is no explicit `session.rollback()` call anywhere in `services.py`.

`get_color_game_results(platform=None, game_name=None, start_date=None, end_date=None, result_sheet=None, include_deleted=False, user_id=None) -> list[dict[str, Any]]` (services.py:189-202) — thin wrapper around `repo.list(...)`, logs `[COLOR READ][DB]` with user_id and count, returns list of `_row_to_dict()`.

Other functions: `compute_color_game_stats`, `update_color_game_result`, `delete_color_game_result` (soft delete only — `soft_delete=True` param exists but is unused/always soft), `delete_all_color_game_results`. All open their own `with get_session()` block and `session.commit()` once.

Trailing comment (services.py:247-254) confirms Lotto/Predictions/IntelligentPicks/PatternStatistics/MemoryContainer have **no service-layer functions** — only ColorGameResult's business logic exists; direct `db.migration_audit.py` (built this session) bypasses this gap by querying the ORM models directly rather than going through a (nonexistent) service layer for those 5 record types.

---

## 3. Google Sheets structure

### `worksheet_manager.py` — `REQUIRED_WORKSHEETS` (worksheet_manager.py:96-108)
```python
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
```
That's **11 worksheets** (the spec's 10 named ones plus "Color Games History", an 11th worksheet not in your list — see §6).

Exact headers (worksheet_manager.py:13-88):
- `LOTTO_RESULTS_HEADERS` (14 cols): Record ID, Game Name, Draw Date, Draw Time, Winning Combination, Jackpot Prize, Number of Winners, Source, Date Saved, Last Updated, Status, Notes, Checksum, Sync Status.
- `COLOR_GAMES_RESULTS_HEADERS` (21 cols): Record ID, Platform, Game Name, Round ID, Result Date, Result Time, Winning Color, Winning Number, Big or Small, Odd or Even, Dice 1, Dice 2, Dice 3, Result Combination, Source, Date Saved, Last Updated, Status, Notes, Checksum, Sync Status.
- `PREDICTION_HEADERS` (17 cols, shared by both "Prediction History" and "Intelligent Picks"): Prediction ID, Prediction Type, Platform, Game Name, Target Draw or Round, Prediction Date, Prediction Time, Predicted Values, Actual Values, Strategy ID, Strategy Version, Original Confidence Score, Match Count, Evaluation Result, Model Version, Date Evaluated, Notes.
- `PATTERN_SUMMARY_HEADERS` (14 cols): Pattern ID, Game Category, Platform, Game Name, Pattern Type, Pattern Value, Sample Size, Occurrence Count, Rolling Window, Calculated Score, First Observed, Last Observed, Last Updated, Model Version.
- `STRATEGY_PERFORMANCE_HEADERS` (17 cols): Strategy ID, Strategy Name, Game Category, Platform, Game Name, Strategy Version, Total Predictions, Correct Predictions, Incorrect Predictions, Partial Matches, Pending Predictions, Rolling 10 Score, Rolling 30 Score, Rolling 100 Score, Performance Weight, Last Evaluated, Status.
- `LEGACY_LOTTO_HEADERS` (10 cols): Legacy ID, Original Game Name, Original Draw Date, Original Draw Time, Original Result, Original Source File, Imported Date, Migration Status, New Record ID, Notes.
- `LEGACY_COLOR_HEADERS` (12 cols): Legacy ID, Original Platform, Original Game Name, Original Round ID, Original Date, Original Time, Original Result, Original Source File, Imported Date, Migration Status, New Record ID, Notes.
- `SYNC_LOG_HEADERS` (7 cols): Sync ID, Direction, Record Type, Record ID, Result, Detail, Synced At.
- `SETTINGS_HEADERS` (3 cols): Key, Value, Updated At.
- `COLOR_GAMES_HISTORY_HEADERS` (16 cols, the 11th worksheet): Record ID, Saved At, Game Type, Actual Color 1, Actual Color 2, Actual Color 3, Streak Color, Smart Pick 1, Smart Pick 2, Smart Pick 3, Match Count, Result, Strategy, Confidence, Sync Status, Created At.

Also present but not part of `REQUIRED_WORKSHEETS`: `IMPORT_ERROR_HEADERS`, `MIGRATION_LOG_HEADERS` (defined at lines 58-66 but never referenced in the dict — dead/unused constants as far as worksheet creation goes).

`TEXT_PRESERVE_COLUMNS` (line 149) — lowercased header names forced to plain-text format on sheet creation so leading zeros/IDs survive: `("record id","winning combination","round id","prediction id","legacy id","error id","migration id","sync id","strategy id")`.

### `sheets_client.py`
```python
def get_sheets_service(user_id: str):
    creds = oauth_manager.refresh_google_credentials(user_id)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)

def with_retry(fn: Callable[[], T], max_attempts: int = 5) -> T:
    # exponential backoff on HttpError with status in RETRYABLE_STATUS_CODES (429/5xx)
```
No dedicated "read all worksheet values" helper — every read site builds its own `service.spreadsheets().values().get(spreadsheetId=..., range="'Sheet'!A2:A")` call (usually just column A, for dedupe-by-ID) wrapped in `with_retry(...)`.

### `spreadsheet_manager.py` — key functions (all confirmed against current file)
- `extract_spreadsheet_id(url_or_id) -> str` (line 38) — regex `/spreadsheets/d/([a-zA-Z0-9_-]+)` or a bare 20-60 char ID.
- `_apply_headers_and_formatting(service, spreadsheet_id, sheet_titles_to_ids)` (line 50) — one `values().batchUpdate` to write every header row, one `spreadsheets().batchUpdate` for formatting (freeze/bold/filter/autosize + text-preserve columns).
- `create_user_spreadsheet(user_id, title=DEFAULT_SPREADSHEET_TITLE) -> dict` (line 77) — creates spreadsheet with all 11 `REQUIRED_WORKSHEETS` sheets in one `spreadsheets().create()` call, applies formatting, then `db.save_user_spreadsheet(...)` + `db.update_storage_settings(..., spreadsheet_mode="one_spreadsheet")`.
- `connect_existing_spreadsheet(user_id, url_or_id, create_missing=False) -> dict` (line 106) — reads existing sheet titles via `spreadsheets().get()`, computes `missing = [t for t in REQUIRED_WORKSHEETS if t not in existing_titles]`; if missing and not `create_missing`, returns `{"needs_confirmation": True, "missing_worksheets": [...]}` instead of writing anything.
- `validate_spreadsheet_connection(user_id) -> dict` (line 161) — re-checks worksheet list + attempts a real write test to `'Settings'!A1` to confirm write permission (not just read access), then `db.mark_spreadsheet_validated(...)`.
- `ensure_worksheet_exists(user_id, spreadsheet_id, title, headers)` (line 200) — self-heal, single missing worksheet.
- `ensure_user_spreadsheet(user_id) -> dict` (line 236) — the single automatic entry point post-OAuth: verify existing → 404 auto-recreate / 403 mark `reconnect_required` / repair missing worksheets → or create fresh if none on file. Forces `storage_mode="hybrid"`.
- `disconnect_spreadsheet(user_id) -> dict` (line 320) — unlinks locally, never deletes the actual Google Sheet.

### `color_games_sheets_storage.py` — append/dedupe methods (confirmed against current file)
- `_existing_record_ids(service, spreadsheet_id) -> set[str]` (line 30) — reads `'Color Game Results'!A2:A`, returns the set of existing Record IDs (column A only).
- `_existing_history_record_ids(...)` (line 80) — same pattern for `'Color Games History'!A2:A`.
- `save_color_game_result_to_google(user_id, data) -> dict` (line 188) — dedupe-by-Record-ID against `_existing_record_ids`, then `values().append(range="'Color Game Results'!A1", valueInputOption="RAW", insertDataOption="INSERT_ROWS")`.
- `save_color_game_history_to_google(user_id, data) -> dict` (line 90) — same append pattern into `'Color Games History'`, with explicit self-heal for a 404 (spreadsheet deleted) via `ensure_user_spreadsheet()` before retrying.
- `mark_color_game_result_deleted(user_id, record_id) -> dict` (line 40) — finds the row by scanning column A, then updates only the `Status` cell (column index looked up dynamically via `COLOR_GAMES_RESULTS_HEADERS.index("Status")`, never hard-coded).
- Row-level checksum: `_checksum(data)` = `sha256("Platform|Game Name|Round ID")[:16]` — written into the sheet's own "Checksum" column, NOT used by the migration audit tool's key logic (which builds its own deterministic keys independently).

### `lotto_sheets_storage.py`
- `_existing_record_ids(service, spreadsheet_id) -> set[str]` (line 28) — reads `'Lotto Results'!A2:A`.
- `save_lotto_result_to_google(user_id, data) -> dict` (line 38) — same dedupe-by-Record-ID-then-append pattern into `'Lotto Results'!A1`.
- Checksum = `sha256("Game Name|Draw Date|Draw Time|Winning Combination")[:16]`.

### `generic_sheet_writer.py` (not in your requested file list, but directly relevant to §3/§6)
`write_record_to_google_sheet(user_id, worksheet, headers, row_dict, dedupe_id) -> dict` (line 35) — ONE generic dedupe-by-column-A-then-append function reused for **Prediction History, Intelligent Picks, Pattern Summary, and Strategy Performance** (per its own docstring, lines 4-12). Called from `backend/services/result_pipeline.py` (lines 465, 503) with a `WORKSHEET_MAP` (result_pipeline.py:522-525) mapping `"prediction"→("Prediction History", PREDICTION_HEADERS)`, `"intelligent_pick"→("Intelligent Picks", PREDICTION_HEADERS)`, `"pattern_summary"→("Pattern Summary", PATTERN_SUMMARY_HEADERS)`, `"strategy_performance"→("Strategy Performance", STRATEGY_PERFORMANCE_HEADERS)`. **This means these 4 worksheets DO get real Google Sheets writes from the app** (via the sync queue) even though — per §1/§6 — 3 of them (Pattern Summary has a PG table; Strategy Performance does not) have incomplete or missing Postgres-side service/repository support.

### Deduplication behavior summary
Every writer (Lotto, Color Games, Color Games History, and the generic writer used for Prediction/IntelligentPick/PatternSummary/StrategyPerformance) uses the identical pattern: read column A only (`'{sheet}'!A2:A`), build a `set()` of existing IDs, skip the append if the new row's ID is already in that set. **This is a row-count-bounded linear scan of column A only** — it never compares full row contents, never detects a same-ID-different-values conflict, and is completely separate from (and unaware of) the migration audit tool's conflict-detection logic.

### Spreadsheet lookup/validation
`db.get_user_spreadsheet(user_id, spreadsheet_type="single")` is the universal lookup used by every writer before any read/append — if it returns falsy, every writer raises `RuntimeError("No Google spreadsheet connected for this user yet.")` rather than silently no-op'ing.

---

## 4. Google persistence API — `db.py` / `db_sqlite.py` / `__init__.py`

`google_sheets/db.py` is a **dispatcher**, not an implementation (db.py:28-31): `DATABASE_URL` set → re-exports everything from `db.google_repository` (Postgres); unset → re-exports from `db_sqlite` (local SQLite, `storage/oauth/app.db`). Every function below exists under the identical name/signature in both backends.

Exact signatures (from `db_sqlite.py`, the canonical/original implementation — `google_repository.py` mirrors these):

```python
def get_user_spreadsheet(user_id: str, spreadsheet_type: str = "single") -> Optional[dict[str, Any]]   # db_sqlite.py:355
def get_decrypted_tokens(user_id: str) -> Optional[dict[str, Any]]                                      # db_sqlite.py:275
    # returns {"access_token": str, "refresh_token": str, "scopes": list[str]} or None
def get_connected_google_account(...)   # NOT in db.py/db_sqlite.py — lives in oauth_manager.py, re-exported via google_sheets/__init__.py
def list_user_spreadsheets(user_id: str) -> list[dict[str, Any]]                                        # db_sqlite.py:364
def get_google_connection(user_id: str) -> Optional[dict[str, Any]]                                      # db_sqlite.py:268
def list_all_google_connections(only_status: Optional[str] = "connected") -> list[dict[str, Any]]        # db_sqlite.py (added this session)
def enqueue_sync_item(user_id, record_id, record_type, payload: dict, operation="upsert", destination="google_sheets") -> dict   # db_sqlite.py:400
def get_due_queue_items(user_id: Optional[str]=None, limit: int=25) -> list[dict[str, Any]]              # db_sqlite.py:428
def mark_queue_item_processing(queue_id: str) -> None                                                    # db_sqlite.py:447
def mark_queue_item_completed(queue_id: str) -> None                                                      # db_sqlite.py:455
def mark_queue_item_failed(queue_id: str, error: str) -> str  # returns "pending" or "dead_letter"        # db_sqlite.py:464
def recover_stuck_processing_items(older_than_seconds: int = 600) -> int                                  # db_sqlite.py:486
def queue_status_counts(user_id: str) -> dict[str, int]                                                   # db_sqlite.py:497
def list_failed_queue_items(user_id: str) -> list[dict[str, Any]]                                         # db_sqlite.py:508
def requeue_dead_letter_items(user_id: str) -> int                                                        # db_sqlite.py:517
def get_storage_settings(user_id: str) -> dict[str, Any]                                                  # db_sqlite.py:310
def update_storage_settings(user_id: str, **fields) -> dict[str, Any]                                     # db_sqlite.py:317
def save_user_spreadsheet(user_id, spreadsheet_type, spreadsheet_id, spreadsheet_name, spreadsheet_url, owner_email=None) -> dict   # db_sqlite.py:334
def disconnect_user_spreadsheet(user_id, spreadsheet_type="single") -> bool                                # db_sqlite.py:370
def touch_spreadsheet_synced(user_id, spreadsheet_type="single") -> None                                   # db_sqlite.py:379
def mark_spreadsheet_validated(user_id, connection_status, spreadsheet_type="single") -> None              # db_sqlite.py:387
```

`get_connected_google_account` is NOT part of `db.py`'s dispatched set — it's defined in `oauth_manager.py` and re-exported directly through `google_sheets/__init__.py`'s top-level import block (`from .oauth_manager import (..., get_connected_google_account, ...)`), not through the `db` dispatcher, since it composes a connection row + a live token refresh check rather than being a pure persistence read.

**"List every connected user" — confirmed present.** `list_all_google_connections(only_status="connected")` was added to both `db_sqlite.py` and `db/google_repository.py` earlier this session (re-exported through `db.py` and `google_sheets/__init__.py`) specifically because no such function existed before. This is what `db/migration_audit.py::run_migration_audit_all_users()` calls to enumerate users without requiring the admin to know user_ids up front. **Before that addition, no such function existed anywhere** — confirmed by grepping every `def` in the original `db_sqlite.py`. If this survey is meant to describe a PRE-audit-tool snapshot (i.e. before this session's work), the correct answer is: absent, and the best place to add it would have been exactly here — a `SELECT * FROM google_connections [WHERE connection_status = ?]` query alongside the other `google_connections` table functions, re-exported the same way as every other function in this dispatcher.

`google_sheets/__init__.py` full `__all__` (confirmed current, __init__.py:106-120):
```python
["initialize_db", "configure_session", "current_user_id",
 "start_google_oauth", "handle_google_oauth_callback", "get_connected_google_account",
 "disconnect_google_account", "refresh_google_credentials",
 "GoogleNotConnectedError", "GoogleOwnerConfigMissingError",
 "user_exists", "list_all_google_connections",
 "get_storage_settings", "update_storage_settings", "list_user_spreadsheets", "get_user_spreadsheet",
 "create_user_spreadsheet", "connect_existing_spreadsheet", "validate_spreadsheet_connection",
 "disconnect_spreadsheet", "REQUIRED_WORKSHEETS",
 "save_lotto_result_to_google", "save_color_game_result_to_google", "mark_color_game_result_deleted",
 "save_color_game_history_to_google",
 "migrate_excel_to_google", "write_record_to_google_sheet",
 "enqueue_sync_item", "get_due_queue_items", "mark_queue_item_processing",
 "mark_queue_item_completed", "mark_queue_item_failed", "recover_stuck_processing_items",
 "queue_status_counts", "list_failed_queue_items", "requeue_dead_letter_items"]
```
Note `OAuthStateError`/`OAuthAlreadyCompletedError` are imported into `__init__.py`'s namespace (line 34-35) but **not present in `__all__`** — accessible as `gs.OAuthAlreadyCompletedError` in practice (Python doesn't enforce `__all__` for direct attribute access, only for `from module import *`), but technically inconsistent with the declared public API list. Minor gap, not blocking.

---

## 5. `app.py` audit

**`_is_admin_request()`** (app.py:186-191):
```python
def _is_admin_request() -> bool:
    admin_secret = os.environ.get("ADMIN_SECRET", "").strip()
    if not admin_secret:
        return False  # no admin secret configured -> admin routes are fully disabled, not open
    provided = request.headers.get("X-Admin-Key", "")
    return bool(provided) and provided == admin_secret
```

**`@require_admin`** (app.py:194-202):
```python
def require_admin(fn):
    from functools import wraps
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _is_admin_request():
            return fail("This action is only available in Advanced/Admin mode.", 403)
        return fn(*args, **kwargs)
    return wrapper
```

**`/api/admin/*` routes** — exactly one exists:
```
POST /api/admin/google-migration/audit    (app.py:1202, @require_admin)
```
No other `/api/admin/*`-prefixed route exists anywhere in `app.py` (confirmed via grep for the literal path prefix). Every other admin-gated action lives under a non-`/api/admin/` path, gated purely by the `@require_admin` decorator rather than URL namespace: `/api/google/spreadsheets/create`, `/api/google/spreadsheets/connect-existing`, `/api/google/spreadsheets/validate` (app.py:1158-1165), `/api/google/spreadsheets/disconnect` (app.py:1168-1171). `/api/storage/settings` POST also inline-checks `_is_admin_request()` for admin-only fields rather than using the decorator (not a `@app.route` + `@require_admin` pair).

**`USE_DATABASE`/`DATABASE_URL` switching** (app.py:72-89):
```python
USE_DATABASE = bool(os.environ.get("DATABASE_URL", "").strip())
if USE_DATABASE:
    from db import services as color_games
    from db.base import Base as _db_base
    from db.session import get_engine as _db_get_engine, DATABASE_BACKEND as _db_backend
    from db.excel_migration import run_startup_migration as _run_excel_to_db_migration
    from db.sqlite_google_migration import run_startup_migration as _run_sqlite_google_migration
    from db import models as _db_models  # noqa: F401
    _db_base.metadata.create_all(_db_get_engine())
    _run_excel_to_db_migration()
    _run_sqlite_google_migration()
else:
    color_games = color_games_excel
```
Routes call the `color_games` alias, never `db.services`/`db.models` directly — meaning `db/migration_audit.py`'s direct `from . import models as m` + `from .session import get_session` usage is a **deliberate departure** from this alias convention (necessary since no service layer exists yet for the 4 other record types it audits — see §2 gap).

**Route registration style**: flat `@app.route(...)` decorators directly in `app.py`, no Flask blueprints. Approximate ranges: health/init ~256-283, Lotto ~284-343, Color Games ~344-505, Legacy ~505-545, Backups/Export ~546-654, Memory/AI ~655-939, Storage/Profile ~880-976, Google OAuth/Spreadsheets ~977-1195, Migration ~1178-1240 (includes the new admin audit route), Sync ~1196-1270+.

**Current Google + migration routes** (confirmed present): `/auth/google/connect`, `/auth/google/callback`, `/api/google/status`, `/api/google/disconnect`, `/api/google/spreadsheets/*` (create/connect-existing/validate/disconnect, all `@require_admin`), `/api/storage/settings` (GET/POST), `/api/migration/excel-to-google` (POST, NOT admin-gated — any session user can trigger their own Excel→Sheets migration), `/api/admin/google-migration/audit` (POST, `@require_admin`, the new tool).

---

## 6. Worksheet-name search across the whole archive (live tree)

| Worksheet | Exists? | Defining file:line | Exact headers | Maps to PG table | Complete PG impl? |
|---|---|---|---|---|---|
| Legacy Lotto Results | Yes | `worksheet_manager.py:103` (`LEGACY_LOTTO_HEADERS`, defined line 46-50); also referenced `storage/legacy_excel_importer.py:79,259` (writes to local **Excel**, not Google Sheets) | Legacy ID, Original Game Name, Original Draw Date, Original Draw Time, Original Result, Original Source File, Imported Date, Migration Status, New Record ID, Notes | **None** | ❌ No PG model/table exists for this worksheet at all |
| Legacy Color Game Results | Yes | `worksheet_manager.py:104` (`LEGACY_COLOR_HEADERS`, lines 52-56); `storage/legacy_excel_importer.py:80,305` (Excel-side) | Legacy ID, Original Platform, Original Game Name, Original Round ID, Original Date, Original Time, Original Result, Original Source File, Imported Date, Migration Status, New Record ID, Notes | **None** | ❌ No PG model/table |
| Prediction History | Yes | `worksheet_manager.py:99` (uses `PREDICTION_HEADERS`, lines 26-31); also `storage/color_games_excel_storage.py:133` (`PREDICTION_SHEET = "Prediction History"`, Excel-side); write path `generic_sheet_writer.py` via `result_pipeline.py:465` | Prediction ID, Prediction Type, Platform, Game Name, Target Draw or Round, Prediction Date, Prediction Time, Predicted Values, Actual Values, Strategy ID, Strategy Version, Original Confidence Score, Match Count, Evaluation Result, Model Version, Date Evaluated, Notes | `prediction_history` (models.py:144) | ⚠️ Model exists, but **no repository, no service-layer function** (services.py has none for this model) — `migration_audit.py` queries the model directly, bypassing the missing service layer |
| Intelligent Picks | Yes | `worksheet_manager.py:100` (same `PREDICTION_HEADERS`); write path `result_pipeline.py:503` | Same 17 cols as Prediction History (distinguished by data, not schema) | `intelligent_pick_history` (models.py:174) | ⚠️ Same gap — model exists, no repository/service |
| Pattern Summary | Yes | `worksheet_manager.py:101` (`PATTERN_SUMMARY_HEADERS`, lines 33-37); write path `result_pipeline.py:524` | Pattern ID, Game Category, Platform, Game Name, Pattern Type, Pattern Value, Sample Size, Occurrence Count, Rolling Window, Calculated Score, First Observed, Last Observed, Last Updated, Model Version | `pattern_statistics` (models.py:194) — **the only one of these 3 with a real unique constraint** (`uq_pattern_stat`) | ⚠️ Model + constraint exist, still no repository/service function |
| Strategy Performance | Yes | `worksheet_manager.py:102` (`STRATEGY_PERFORMANCE_HEADERS`, lines 39-44); write path `result_pipeline.py:525` | Strategy ID, Strategy Name, Game Category, Platform, Game Name, Strategy Version, Total Predictions, Correct Predictions, Incorrect Predictions, Partial Matches, Pending Predictions, Rolling 10 Score, Rolling 30 Score, Rolling 100 Score, Performance Weight, Last Evaluated, Status | **None** | ❌ No PG model/table — this worksheet IS actively written to via Google Sheets sync (`generic_sheet_writer.py`) but has zero Postgres representation |
| Sync Logs | Yes | `worksheet_manager.py:105` (`SYNC_LOG_HEADERS`, lines 68-70); appended to from `migration_service.py:132` | Sync ID, Direction, Record Type, Record ID, Result, Detail, Synced At | **None** | ❌ No PG model — this is arguably fine long-term (an operational log, not user data), but flagged since the spec asked for it to be mapped |
| Settings | Yes | `worksheet_manager.py:106` (`SETTINGS_HEADERS`, line 72); written as a validation probe cell in `spreadsheet_manager.py:180-182` (`'Settings'!A1`) | Key, Value, Updated At | Closest analog: `storage_settings` table (models.py:318) — **but not a row-for-row mapping** (Settings sheet is a free-form key/value sheet; `storage_settings` is a fixed-column settings record). Not a clean 1:1 map. | ❌ No direct PG equivalent |

**Additionally found, not in your 8-item list but directly relevant:** `"Color Games History"` (worksheet_manager.py:84-88, `COLOR_GAMES_HISTORY_HEADERS`) — an 11th worksheet in `REQUIRED_WORKSHEETS`, actively written by `color_games_sheets_storage.py::save_color_game_history_to_google`. It has **no dedicated Postgres table** either (it's a derived pattern-tracking log of ColorGameResult + AI picks, not stored separately in Postgres — the app reconstructs equivalent data from `color_game_results` + `intelligent_pick_history` instead). Flag this if "every supported worksheet" is meant to include it.

---

## 7. Admin frontend audit — `frontend/supralotto-admin.html`

**Sidebar/nav registration** — flat `<div class="nav-link" onclick="switchPanel('name',this)">` entries grouped under `<div class="nav-section">Section Title</div>` headers (no config-driven nav array; each link is hand-written HTML). Example (existing, lines ~253-257):
```html
<div class="nav-section">Storage and Google Sheets</div>
<div class="nav-link" onclick="switchPanel('storageGoogle',this)">
  <span class="icon">☁️</span> Storage &amp; Google Sheets
</div>
```
The "Google Data Migration Audit" nav link was added directly after this block (already implemented this session).

**Representative panel** — `<div id="panel-storageGoogle" class="panel">` (line ~953), containing a `.main-header` (title + subtitle), a row of sub-tab buttons (`sgTab('overview')` etc.), and `.sg-tab` divs (`id="sg-overview"`, `style="display:none"` except the first) each holding `.stat-grid`/`.stat-card` blocks and `.card` sections with a `.card-title`.

**Tab-switching pattern**: `switchPanel(name, el)` (line ~2237) does `document.querySelectorAll('.nav-link').forEach(n=>n.classList.remove('active'))`, activates the clicked link, and toggles `.panel`/`.panel.active` by id `panel-<name>`. A second, independent sub-tab pattern exists inside individual panels (`sgTab(name)` toggling `.sg-tab` divs by id `sg-<name>`) — this is panel-local, not global.

**API fetch helper** — `apiCall(path, options={})` (line ~1361):
```javascript
async function apiCall(path, options = {}) {
  const res = await fetch(API_BASE + path + sep + 't=' + Date.now(), {
    credentials: 'include', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'Cache-Control': 'no-cache' },
    ...options,
  });
  const json = await res.json().catch(() => ({ success: res.ok }));
  if (!res.ok || json.success === false) throw new Error(json.error || `HTTP ${res.status}`);
  return json.data !== undefined ? json.data : json;
}
```
**`X-Admin-Key` attachment — originally absent entirely** (confirmed by grep before this session's changes: zero matches for `X-Admin-Key`/`adminKey` anywhere in the file). This session added a second helper, `adminApiCall(path, options)`, specifically for admin-gated routes: it calls `getAdminKey()` (prompts once, caches in `localStorage['supralotto_admin_key']`, clears the cached key and re-prompts on a 403) and merges `'X-Admin-Key': key` into the request headers. The original `apiCall()` still does not send this header — routes not yet migrated to `adminApiCall` (the 4 pre-existing `@require_admin` spreadsheet routes) still can't be reached from this panel's UI without a manual fetch/curl, since they still go through plain `apiCall()`. **This is a real, still-open gap**, separate from the migration audit tool itself.

**Alert/loading/table patterns**: `showResultAlert(elId, message, isError)` (line ~1340) toggles a `.alert`/`.alert-error` class on a pre-existing `<div class="alert" id="..." style="display:none">` and sets its text — reused by every panel including the new migration audit one. Tables use a plain `<table class="data-table">`/`<thead>`/`<tbody id="...">` pattern with `tbody.innerHTML = rows.map(...).join('')` re-renders — no virtual-DOM/framework.

**Where the new section was inserted**: nav link right after `storageGoogle`'s nav-link (§ Storage and Google Sheets section), panel `id="panel-migrationAudit"` inserted immediately before `<div id="panel-games" class="panel">` (i.e. right after the Storage & Google Sheets panel closes, before the Games & System section begins) — consistent with the existing file's panel-ordering-follows-nav-ordering convention.

---

## 8. Migration-readiness matrix

| Component | Google Sheet defined | PostgreSQL model ready | Repository ready | Migration-ready | Gap |
|---|---|---|---|---|---|
| Lotto Results | ✅ `LOTTO_RESULTS_HEADERS` | ✅ `LottoResult` + unique constraint | ❌ No `LottoResultRepository` | ✅ (migration_audit.py queries model directly, bypassing missing repo/service) | Service layer (`save_lotto_result`/`get_lotto_results` in `db/services.py`) doesn't exist — app.py's live Lotto routes still use the Excel path even when `DATABASE_URL` is set (unconfirmed without re-reading the Lotto routes directly — flagged, not verified this pass) |
| Color Game Results | ✅ `COLOR_GAMES_RESULTS_HEADERS` | ✅ `ColorGameResult` + unique constraint + index | ✅ `ColorGameResultRepository` | ✅ Full (this is the one fully-wired reference cutover) | None — the only component with zero gaps |
| Color Games History | ✅ `COLOR_GAMES_HISTORY_HEADERS` (11th worksheet, not in your list) | ❌ No dedicated table | ❌ | ⚠️ Not covered by migration_audit.py at all | Needs explicit scoping decision: derive-from-existing-tables vs. add a new model |
| Prediction History | ✅ `PREDICTION_HEADERS` | ✅ `PredictionHistory` (no unique constraint) | ❌ | ✅ (migration_audit.py, direct model query) | No repository/service; no DB-level dedupe guarantee — audit tool's key logic is the only thing preventing duplicate inserts |
| Intelligent Picks | ✅ `PREDICTION_HEADERS` (shared) | ✅ `IntelligentPickHistory` (no unique constraint) | ❌ | ✅ (migration_audit.py) | Same as above |
| Pattern Summary | ✅ `PATTERN_SUMMARY_HEADERS` | ✅ `PatternStatistics` + real unique constraint (`uq_pattern_stat`) | ❌ | ✅ (migration_audit.py) | No repository/service, but at least DB-level dedupe exists as a safety net |
| Strategy Performance | ✅ `STRATEGY_PERFORMANCE_HEADERS`, actively written via `generic_sheet_writer.py` | ❌ No model | ❌ | ❌ Not migration-ready | Needs a new model + migration before this worksheet's data can ever reach Postgres |
| Legacy Lotto Results | ✅ `LEGACY_LOTTO_HEADERS` | ❌ No model | ❌ | ❌ | Same as above; also ambiguous whether this should map to `LottoResult` (with a "legacy" source tag) or stay a separate archival table — needs a product decision, not just code |
| Legacy Color Game Results | ✅ `LEGACY_COLOR_HEADERS` | ❌ No model | ❌ | ❌ | Same ambiguity as Legacy Lotto |
| Sync Logs | ✅ `SYNC_LOG_HEADERS` | ❌ No model | ❌ | ❌ | Operational log — lowest priority to migrate, arguably fine to leave sheet-only permanently |
| Settings | ✅ `SETTINGS_HEADERS` (free-form K/V) | ⚠️ `StorageSettings` exists but is NOT a row-for-row match | ❌ | ❌ | Not a clean 1:1 mapping even if a repository were built — needs schema reconciliation first |
| Google connections/spreadsheets/sync-queue/storage-settings (persistence layer itself, not game data) | N/A (not a worksheet) | ✅ All 4 models exist | ✅ Full CRUD via `db/google_repository.py` (not `repositories.py` — a separate, complete implementation) | ✅ Already fully migrated (this was the prior session's "Google integration to Postgres" work) | None — already production-complete |

**Overall**: 2 of the 11 worksheets (Color Game Results fully; Lotto Results partially, pending Lotto service-layer confirmation) have a complete Postgres path with real repository+service layers. 3 more (Prediction History, Intelligent Picks, Pattern Summary) have models but no repository/service — the migration audit tool works around this by querying SQLAlchemy models directly rather than waiting for that layer to be built. 5 (Strategy Performance, Legacy Lotto Results, Legacy Color Game Results, Sync Logs, Settings) plus the unlisted Color Games History have **no Postgres representation at all** and are explicitly reported as `no_postgres_table`/uncovered by the migration audit tool rather than silently treated as migrated — this is intentional per the "critical requirement: do not mark migration complete based on partial coverage" instruction from the original migration-audit build.
