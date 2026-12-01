# Neon PostgreSQL migration — status and how to extend it

## What's live now

- `backend/db/` — SQLAlchemy engine/session with the required auto-detect
  (`DATABASE_URL` set -> Postgres/Neon, unset -> local SQLite file at
  `backend/db/supralotto_dev.db`).
- All 11 required models exist in `backend/db/models.py`: `User`,
  `ColorGameResult`, `LottoResult`, `PredictionHistory`,
  `IntelligentPickHistory`, `PatternStatistics`, `MemoryContainer`,
  `GoogleConnection`, `GoogleSpreadsheet`, `SyncQueueItem`,
  `StorageSettings`.
- Alembic is wired (`backend/alembic.ini`, `backend/alembic/env.py`) and the
  initial migration (`backend/alembic/versions/0001_initial_schema.py`)
  creates all 11 tables.
- **Color Game Results is the fully-wired, tested reference cutover**:
  `backend/db/repositories.py` (`ColorGameResultRepository`) +
  `backend/db/services.py` implement the exact same function names,
  signatures, and dict-shaped return values as
  `backend/storage/color_games_excel_storage.py`. `app.py` and
  `services/result_pipeline.py` both select between the two modules with a
  single `if os.environ.get("DATABASE_URL")` check — no route code changes
  were needed for Color Games specifically because the contract is
  identical.
- `backend/db/excel_migration.py` runs automatically at app startup
  (`app.py`, only when `DATABASE_URL` is set) and backfills any Color Game
  Excel row not already present in the DB, matched by Record ID — safe to
  run on every boot.
- `backend/db/excel_export.py` writes the DB's current Color Game Results
  state back out to the same `.xlsx` file, called best-effort from the
  background stage in `result_pipeline.py` after every save — Excel is now
  export-only for this entity when `DATABASE_URL` is set.
- Google Sheets sync is untouched — it already only depends on
  `color_storage.get_color_game_results()`'s return shape, which is
  identical either way.

## What still needs the same treatment

Only **Color Game Results** got the full repository+service+route cutover
in this pass. The remaining 8 models have tables and are ready to receive
data, but their equivalent `backend/storage/*.py` / `backend/memory/*.py`
Excel/SQLite modules are still what the app actually reads/writes for:

- Lotto Results (`storage/lotto_excel_storage.py`)
- Prediction History / Intelligent Pick History (currently inside
  `color_games_excel_storage.py`'s "Prediction History" sheet and the
  frontend's client-side Smart Pick state)
- Pattern Statistics (currently computed on-the-fly, not persisted as its
  own table anywhere yet)
- Memory Container (`memory/memory.db`, a separate SQLite DB —
  `memory/database.py` / `memory/schema.py`)
- Google Connections / Google Spreadsheets / Sync Queue / Storage Settings
  (`google_sheets/db.py`, a second separate SQLite DB — `storage/oauth/app.db`)

**To extend the pattern to any of these**, follow the exact shape Color
Game Results used:

1. Add a `<Model>Repository` class to `backend/db/repositories.py`
   (select/add/update/soft-delete against the model — copy
   `ColorGameResultRepository` and adjust field names).
2. Add functions to `backend/db/services.py` with the SAME names/signatures
   as the existing Excel/SQLite module's public functions, returning the
   SAME dict shape (same keys the frontend/app.py already expect).
3. Add a migration function to `backend/db/excel_migration.py` (or a new
   `sqlite_migration.py` for `memory.db`/`app.db`, following the same
   idempotent "skip if id already exists" pattern).
4. In `app.py` (and `google_sheets/*.py` for the OAuth-related tables),
   swap the import behind the same `if os.environ.get("DATABASE_URL")`
   check already used for Color Games.
5. Add the export function to `excel_export.py` if that entity should also
   round-trip to a human-readable Excel export.

Doing all 8 in one pass was intentionally not attempted here — each one
touches a different existing module with its own quirks (two separate
SQLite databases for memory and Google OAuth state, a client-side-only
Prediction/Intelligent-Pick concept, Pattern Statistics that don't
currently exist as persisted rows anywhere), and rushing all of them
without the ability to run/test against a real Neon instance in this
environment risked exactly what the migration spec explicitly forbids:
breaking the existing frontend. Color Game Results was chosen as the proof
of concept because it's the entity this session already has the deepest,
most recently-verified understanding of (save/read/delete/scope/dedupe all
freshly audited).

## Deploying this

1. Create a Neon project, copy its connection string.
2. `pip install -r backend/requirements.txt` (adds SQLAlchemy, Alembic,
   psycopg2-binary).
3. Set `DATABASE_URL` in Render's environment variables (and locally in
   `.env` if you want to test against Neon before deploying — leave it
   unset to keep using local SQLite/Excel for dev).
4. Run migrations against Neon:
   ```
   cd backend
   alembic upgrade head
   ```
   (Alembic reads the connection string from `backend/db/session.py`
   automatically — nothing to configure in `alembic.ini` itself.)
5. Deploy. On boot, with `DATABASE_URL` set, the app logs
   `[DATABASE] DATABASE_URL is set — using Postgres/SQLAlchemy backend`
   and runs the one-time Excel->DB backfill automatically
   (`[EXCEL->DB MIGRATION] Color Games: scanned=... inserted=... skipped_existing=...`).
6. Verify: save a new Color Game result, refresh, confirm it persists —
   then check the Neon console's table browser to see the row directly.
