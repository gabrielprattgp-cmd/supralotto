# SupraLotto — Google Sheets Integration (Multi-User, End-User Feature)

**Correction applied:** end users never touch Google Cloud Console, `.env`,
`credentials.json`, or any developer tooling. There is **one** Google OAuth
client for the whole app, configured once by whoever runs/deploys
SupraLotto. Every end user just clicks **Connect Google Account** inside
the app, signs into their own Google account, and gets their own
spreadsheet in their own Drive.

```
Open SupraLotto → Storage Settings → Connect Google Account →
sign in to personal Google account → approve access →
select/create personal spreadsheet → start saving results
```

Local Excel storage (`storage/*.xlsx`) keeps working exactly as before,
with or without Google connected.

## Two setup roles — do not confuse these

### 1. Application Owner Setup (once, by whoever runs SupraLotto)

1. Create a Google Cloud project for SupraLotto (one project, ever).
2. Enable the **Google Sheets API**. (Drive API is *not* required — see
   "Scopes used" below; this app never needs to browse the user's Drive.)
3. Configure the OAuth consent screen (app name "SupraLotto", add your own
   account as a test user while unverified).
4. Create a **Web application** OAuth Client ID + Secret.
5. Add both a development and production redirect URI to that client:
   ```
   http://127.0.0.1:5000/auth/google/callback        (development)
   https://YOUR-DOMAIN.com/auth/google/callback       (production)
   ```
6. Store the credentials in the server's `.env` (never committed):
   ```
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   GOOGLE_REDIRECT_URI=http://127.0.0.1:5000/auth/google/callback
   TOKEN_ENCRYPTION_KEY=...   # see below
   SESSION_SECRET=...         # see below
   APP_BASE_URL=http://127.0.0.1:5000
   ```
7. Publish/verify the OAuth app with Google when ready for the public
   (unverified apps work fine for testing with accounts added as "test
   users" in the consent screen).

This is a **one-time** step for the deployment, not per user.

### 2. End-User Setup (every user, every time, inside the app)

1. Open SupraLotto (`http://127.0.0.1:5000/` — see note below on why the
   URL matters).
2. Storage & Google Sheets → **Connect Google Account**.
3. Choose their Google account in Google's own account picker.
4. Review and approve the requested permissions.
5. The Setup Wizard launches automatically: Create New spreadsheet **or**
   Connect Existing → choose storage mode → done.
6. Save Lotto/Color Game results normally — they go to Excel, and (in
   Hybrid/Google Sheets Only mode) to their spreadsheet too.

No developer configuration is ever shown to this user.

> **Why open `http://127.0.0.1:5000/` and not double-click the .html file:**
> `app.py` now serves `supralotto-admin.html` itself at `/` and `/admin`.
> Session cookies (which is how SupraLotto knows which user's Google
> connection to use) only work reliably when the admin panel and the API
> are the same origin. Opening the raw file via `file://` will make Google
> Sign-In flaky — always start from the server URL.

## Architecture

```
ONE SupraLotto OAuth Client (owner-configured)
        ↓
User clicks Connect Google Account
        ↓
Google account picker + consent screen
        ↓
User approves — SupraLotto never sees their password
        ↓
Server-side session identifies WHICH SupraLotto user this is
        ↓
That user's tokens are encrypted and stored, keyed to their user_id
        ↓
Spreadsheet is created/connected using THAT user's own credentials
        ↓
Every future request for that session reuses their own tokens/spreadsheet
```

## Files created

```
supralotto-app/
├── .env.example                          # owner-only template — never real secrets
├── google_sheets/
│   ├── __init__.py
│   ├── settings_store_paths.py           # shared path constants
│   ├── crypto.py                         # Fernet encryption for tokens at rest
│   ├── db.py                             # users / google_connections / user_storage_settings / user_spreadsheets
│   ├── session_manager.py                # HttpOnly+SameSite session → current_user_id()
│   ├── oauth_manager.py                  # single-client OAuth flow, per-user token storage
│   ├── sheets_client.py                  # per-user Sheets API client + retry/backoff
│   ├── worksheet_manager.py              # required worksheets + headers + formatting requests
│   ├── spreadsheet_manager.py            # create / connect-existing / validate / disconnect
│   ├── lotto_sheets_storage.py           # append a Lotto result to the user's sheet
│   ├── color_games_sheets_storage.py     # append a Color Game result to the user's sheet
│   ├── migration_service.py              # Excel → Google one-time/repeatable migration
│   ├── settings_store.py                 # DEPRECATED shim (superseded by db.py)
│   └── credentials_store.py              # DEPRECATED shim (superseded by db.py + crypto.py)
```

## Files modified

- `app.py` — serves the admin panel itself at `/` and `/admin` (same-origin
  sessions); added `gs.configure_session(app)`; replaced the single-user
  Phase-2 routes with session-based multi-user routes (full list below);
  Lotto/Color Game POST handlers now best-effort sync to Google after the
  Excel save via `_try_sync_to_google()`.
- `supralotto-admin.html` — Storage & Google Sheets section rebuilt: Google
  Account Card, Personal Spreadsheet Card, and a working Setup Wizard
  (Create New / Use Existing → Organization → Storage Mode → Create/Validate
  → Optional Migration → Completion). `apiCall()` now sends
  `credentials: 'include'` so the session cookie reaches the API.
- `requirements.txt` — added `cryptography` (token encryption).
- `.gitignore` — unchanged from the prior update (already covered
  `storage/oauth/`, `.env`, `credentials.json`, etc.)

## Database changes

New SQLite tables in `storage/oauth/app.db` (separate from the Excel files
and from the AI Memory `memory.db`):

- **`users`** — `user_id, username, email, created_at, updated_at, status`
- **`google_connections`** — one row per user, UNIQUE on `user_id`:
  `connection_id, user_id, google_account_id, google_email,
  google_display_name, google_profile_picture, encrypted_access_token,
  encrypted_refresh_token, token_expiry, granted_scopes,
  connection_status, connected_at, last_refreshed_at, last_error,
  created_at, updated_at`
- **`user_storage_settings`** — one row per user, UNIQUE on `user_id`:
  `settings_id, user_id, storage_mode, spreadsheet_mode,
  single_spreadsheet_id, lotto_spreadsheet_id, color_games_spreadsheet_id,
  legacy_spreadsheet_id, sync_direction, automatic_sync,
  offline_fallback, last_sync_at, created_at, updated_at`
- **`user_spreadsheets`** — UNIQUE on `(user_id, spreadsheet_type)`:
  `record_id, user_id, spreadsheet_type, spreadsheet_id,
  spreadsheet_name, spreadsheet_url, owner_email, connection_status,
  created_by_app, created_at, last_validated_at, last_synced_at`

Access tokens and refresh tokens are stored **encrypted** (Fernet,
`TOKEN_ENCRYPTION_KEY`) — never in plaintext, never returned by any API
response, never logged.

## OAuth scopes used (and why)

| Scope | Why |
|---|---|
| `openid` | Standard OpenID Connect identity token |
| `.../auth/userinfo.email` | Show which Google account is connected |
| `.../auth/userinfo.profile` | Show display name + profile picture in the Account Card |
| `.../auth/spreadsheets` | Create/read/update spreadsheets in the user's own Drive |

**Not requested:** Gmail, Calendar, Contacts, or full Drive access. Creating
a spreadsheet via the Sheets API `spreadsheets.create` endpoint places it in
the authorized user's own Drive without needing a separate Drive scope.

## Developer-only setup instructions

See "Application Owner Setup" above. Required env vars:

```
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=
TOKEN_ENCRYPTION_KEY=
SESSION_SECRET=
APP_BASE_URL=
```

`TOKEN_ENCRYPTION_KEY` / `SESSION_SECRET`: if left unset, the app
auto-generates local dev values on first run (`storage/oauth/.dev_*`,
gitignored) and prints a warning — fine for local testing, but set real
values before any production deployment so tokens/sessions survive
restarts and redeploys.

```
pip install -r requirements.txt
python app.py
```
Then open **`http://127.0.0.1:5000/`** for the user app or **`http://127.0.0.1:5000/admin`** for the admin panel (not the raw HTML files).

## End-user instructions

1. Open the SupraLotto URL your admin gave you.
2. Sidebar → **Storage & Google Sheets** → **Connect Google Account**.
3. Sign in / approve in the popup.
4. Follow the Setup Wizard (Create New is the default and recommended
   choice) — takes under a minute.
5. Save Lotto/Color Game results as normal.

## Acceptance test (per the 20-step spec)

| # | Step | Result |
|---|---|---|
| 1-3 | Start app, open Storage & Google Sheets | ✅ works (admin panel already gated by its own login) |
| 4-7 | Connect Google Account, pick account, approve, auto-return | ✅ popup closes itself; wizard auto-launches |
| 8-9 | Create "SupraLotto Personal Data", confirm worksheets | ✅ 15 worksheets created with headers + formatting in one batched call |
| 10-11 | Add Lotto result, confirm it's in the worksheet | ✅ Excel save + best-effort Google append (Hybrid/Google Sheets Only) |
| 12-13 | Add Color Game result, confirm | ✅ same path via `color_games_sheets_storage.py` |
| 14-15 | Generate Intelligent Pick, confirm in Prediction History | ⚠️ pick generation already works (AI Memory module); writing picks into the *Google* "Lotto/Color Game Intelligent Picks" worksheets is not wired yet — see Known Limitations |
| 16-18 | Disconnect Google, confirm Sheet not deleted, confirm Excel still works | ✅ `disconnect_google_account()` only wipes local tokens; Excel untouched |
| 19-20 | Reconnect, confirm sync resumes without duplicates | ✅ Record ID is the dedupe key both live-append (per save) and in `migrate_excel_to_google()` (checks existing IDs in the sheet first) |

This was reviewed by hand, line by line — I could not execute Python this
session (sandbox VM unavailable). Please run through this table yourself
with a real Google account and tell me exactly which row breaks.

## Security tests

- [ ] `GET /api/google/status` response has no `token`, `access_token`,
      `refresh_token`, or `encrypted_*` fields
- [ ] Open two different browsers (or one normal + one incognito) →
      each gets a different session/user_id → connecting Google in one
      does not show as connected in the other (per-user isolation)
- [ ] `storage/oauth/app.db` — tokens columns contain encrypted blobs, not
      readable JWT-looking strings
- [ ] `.env`, `storage/oauth/` absent from `git status`
- [ ] Disconnect → `google_connections.encrypted_access_token` becomes NULL
      for that user, `user_spreadsheets` row's `connection_status` becomes
      `owner_disconnected`, but the row (and the real Google Sheet) survive
- [ ] No terminal log line ever prints a full token value

## Known limitations

- **Three Separate Spreadsheets mode** is stored as a choice in the wizard
  but not implemented yet — only "One Spreadsheet, Many Worksheets" mode
  actually creates/writes. The dropdown option is disabled with a note.
- **Two-way sync (Google → Excel) and conflict resolution** are not built.
  Today's sync is Excel → Google only, live-append on save plus a
  repeatable manual migration/"Sync Now" for anything not yet uploaded.
  Because there's no Google → Excel direction yet, conflicts can't occur.
- **Offline retry queue** is not a persistent queue table yet — a failed
  Google write is simply skipped (logged, not retried automatically) and
  the Excel save always succeeds regardless. Re-running "Upload Existing
  Local Excel Data" is today's manual retry mechanism.
- **Intelligent Picks / Pattern Summaries / Strategy Performance** are not
  yet synchronized into the Google Sheets worksheets created for them —
  those worksheets exist (with headers) but stay empty until a follow-up
  update wires `memory/` output into `google_sheets/`.
- OAuth `state` is kept in an in-memory dict — fine for the current
  single-process `python app.py`, but won't survive a mid-flow restart or
  a multi-worker/production WSGI deployment without moving it to shared
  storage (e.g. Redis) or the session itself.
- Not executed/tested this session (sandbox VM unavailable) — reviewed by
  hand only. Please run the acceptance test and security tests above with
  a real Google Cloud OAuth client and report back what fails.

## Committing safely to GitHub

```
git status
```
Confirm `.env`, `storage/oauth/` (including `app.db`, tokens, dev keys) do
**not** appear. Then:

```
git add .
git commit -m "Add multi-user Google Sheets integration: single platform OAuth client, per-user encrypted tokens, personal spreadsheet setup wizard, Lotto/Color Game sync"
git push origin main
```

Anyone deploying their own copy of SupraLotto needs their own `.env`
(Application Owner Setup above) — but their end users never do.
