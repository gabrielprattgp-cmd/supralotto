# SupraLotto — Split Deployment Architecture

> **⚠️ Superseded:** the "Cloudflare Pages serves the frontend directly,
> browser calls the Render backend cross-origin" setup described in most of
> this file is what caused the "Connected until F5, then reverts to Not
> Connected" production bug — cross-site cookies aren't reliable across a
> full reload in modern browsers. **Skip straight to "Current architecture:
> same-origin Cloudflare Worker proxy" below** for the setup that's
> actually deployed now. The rest of this file (folder structure, `git mv`
> commands, backend env vars) is still accurate and still applies — only
> "how the frontend is hosted and reaches the backend" changed.

## Current architecture: same-origin Cloudflare Worker proxy

The browser now only ever talks to **one origin** — the Cloudflare Worker
(e.g. `https://supralotto-app.pagesph.workers.dev`). That Worker serves the
static frontend AND proxies `/api/*` + `/auth/*` server-to-server to the
Flask backend on Render. The Render URL (`https://supralotto-api.onrender.com`)
is never called from browser JavaScript anymore.

```
Browser
  │  (same origin: supralotto-app.pagesph.workers.dev)
  ▼
Cloudflare Worker (frontend/worker.js)
  ├── /            → static asset (index.html, config.js, ...)
  ├── /api/*       → fetch()'d server-side to https://supralotto-api.onrender.com/api/*
  └── /auth/*      → fetch()'d server-side to https://supralotto-api.onrender.com/auth/*
  ▼
Render (backend/app.py, Flask, gunicorn)
```

Why this fixes the F5 bug: previously the session cookie the backend set
was a **cross-site** cookie from the browser's point of view (frontend and
backend were different registrable domains). Browsers are increasingly
aggressive about not persisting/sending cross-site cookies reliably across
a fresh navigation, even with `SameSite=None; Secure`. Routing everything
through the Worker means the cookie is set and read against the Worker's
own origin — an ordinary **first-party** cookie, which behaves normally
across reloads.

### 1. Files involved (all at the REPO ROOT, not inside frontend/)

- `worker/index.js` — the Worker script (static asset serving + proxy).
- `wrangler.jsonc` — Worker + Assets binding config; `assets.directory`
  points at `./frontend`, so the frontend folder itself needs no Worker
  files of its own.
- `package.json` — `npm run deploy` → `wrangler deploy`, `npm run dev` →
  `wrangler dev`.
- `frontend/config.js` — `window.SUPRALOTTO_API_BASE = ""` (relative URLs).
- `frontend/worker.js` and `frontend/wrangler.toml` are deprecated stubs
  left in place only so a stale reference doesn't 404 confusingly — the
  real files are the root-level ones above. Safe to delete.

### 2. Deploy the Worker (Cloudflare)

From the **repo root** (not `frontend/`):
```bash
npm install
npx wrangler login   # first time only
npm run deploy
```

First deploy registers the Worker under your Cloudflare account and gives
you its `*.workers.dev` URL (or bind it to a custom domain in the
Cloudflare dashboard under Workers & Pages → your Worker → Settings →
Domains & Routes, if you have one).

**Cloudflare dashboard build settings** (if connecting this repo via the
dashboard's Git integration instead of deploying from your machine):
- **Root directory:** `/`
- **Build command:** `npm install`
- **Deploy command:** `npm run deploy`

The deploy config comes entirely from `wrangler.jsonc` at the repo root.

If `BACKEND` in `worker/index.js` ever needs to change (e.g. you move off
Render), edit the constant at the top of `worker/index.js` and redeploy —
it's intentionally a plain hard-coded constant, not a secret, so no
Cloudflare environment variable is needed for it.

**If `/auth/google/connect` (or any `/api/*`/`/auth/*` route) 404s in
production:** it almost always means either (a) the Worker was never
actually deployed (run `npm run deploy` from the repo root and check the
Cloudflare dashboard shows a successful deployment), or (b)
`frontend/config.js` was pointed back at
`https://supralotto-api.onrender.com` directly instead of `""` — that
routes browser calls around the Worker entirely, straight to Render,
which doesn't serve the frontend's static assets and isn't same-origin.
Confirm `window.SUPRALOTTO_API_BASE` is exactly `""` in production.

### 3. Update Render environment variables

In the Render dashboard → your backend service → Environment, set:
```
GOOGLE_REDIRECT_URI=https://supralotto-app.pagesph.workers.dev/auth/google/callback
APP_BASE_URL=https://supralotto-app.pagesph.workers.dev
FRONTEND_URL=https://supralotto-app.pagesph.workers.dev
ALLOWED_ORIGINS=https://supralotto-app.pagesph.workers.dev
```
Replace `supralotto-app.pagesph.workers.dev` with your actual Worker domain
if different. Save — Render redeploys automatically on env var changes.

(`ALLOWED_ORIGINS`/CORS is effectively a defense-in-depth setting now,
since the browser never makes a cross-origin request to Render directly
through the normal app flow — but keep it accurate for any direct
API testing you do with curl/Postman.)

### 4. Update the Google Cloud OAuth Client

Google Cloud Console → APIs & Services → Credentials → your OAuth 2.0
Client ID → **Authorized redirect URIs** → replace (or add, then remove
the old one once confirmed working) the Render callback URL with:
```
https://supralotto-app.pagesph.workers.dev/auth/google/callback
```
This must match `GOOGLE_REDIRECT_URI` above exactly (scheme, host, path —
no trailing slash). Save. Google OAuth changes can take a few minutes to a
few hours to propagate; if you get `redirect_uri_mismatch` immediately
after saving, wait and retry.

### 5. Deploy order

```bash
# 1. Push code (worker/index.js, wrangler.jsonc, package.json, config.js, index.html fixes)
git add .
git commit -m "Add same-origin Cloudflare Worker proxy at repo root; fix nested Profile/StorageSettings screens; fix API_BASE falsy-empty-string bug"
git push origin main

# 2. Deploy the Worker (from the REPO ROOT)
npm install
npm run deploy

# 3. Update Render env vars (dashboard, see step 3 above) — triggers auto-redeploy

# 4. Update the Google Cloud OAuth redirect URI (see step 4 above)
```

### 6. Acceptance test (run in order, in an incognito/private window)

1. Open `https://supralotto-app.pagesph.workers.dev` — disconnected state.
2. Profile → Data Storage → **Connect Google Sheets**.
3. Complete Google consent.
4. Popup closes automatically.
5. Profile card updates to Connected — no manual refresh.
6. Press **F5** (full reload).
7. Still shows Connected. *(This is the step that was broken before the proxy — confirms the fix.)*
8. Profile screen content is fully visible — not blank.
9. Spreadsheet Setup Wizard appears automatically (no spreadsheet yet).
10. Click **Create New SupraLotto Spreadsheet** — succeeds.
11. Spreadsheet name and **Open Google Sheet** button appear, no F5.
12. Press F5 again.
13. Both Google account and spreadsheet are still connected.
14. Save a Lotto result in the app → open the Google Sheet → confirm the row appears in "Lotto Results".
15. Save a Color Game result → confirm it appears in "Color Game Results".

Do not consider this fixed until steps 6–7 and 12–13 pass — those are
specifically what a cross-site cookie setup fails.

---

# Original split-deployment reference (folder layout, backend env vars, Render/Railway config)

The sections below (folder structure, `git mv` commands, `render.yaml`,
`Procfile`, backend environment variables) are unchanged and still apply —
only the frontend hosting method (Worker instead of plain Pages + direct
cross-origin calls) changed, per the section above.

## Original architecture description

```
frontend/   HTML + CSS + JS (static, no server logic)  →  Cloudflare Pages
backend/    Flask + Google OAuth + Excel + SQLite + AI Memory + REST API  →  Render or Railway
```

Cloudflare Pages serves static files only — it will never run `app.py`,
never see a `.py` file, and never touch Excel/SQLite. All of that stays on
the Python backend, unchanged in logic, only reachable now via HTTPS REST
calls instead of being served from the same process as the HTML.

## Target folder structure

```
supralotto-app/
├── frontend/
│   ├── index.html                 (the mobile user app)
│   ├── supralotto-admin.html      (the admin panel)
│   ├── oauth-complete.html        (OAuth popup landing page)
│   └── config.js                  (points the frontend at your backend URL)
│
├── backend/
│   ├── app.py
│   ├── requirements.txt
│   ├── Procfile
│   ├── runtime.txt
│   ├── railway.json
│   ├── .env.example
│   ├── storage/                   (Excel engine — unchanged)
│   ├── memory/                    (SQLite AI Memory — unchanged)
│   ├── google_sheets/             (Google OAuth + Sheets — unchanged)
│   └── config/
│       └── pattern_engine.json
│
├── render.yaml                    (stays at repo root — Render reads it from there)
├── README_EXCEL_STORAGE.md
├── README_AI_MEMORY.md
├── README_GOOGLE_SHEETS.md
└── DEPLOYMENT.md                  (this file)
```

## Why I didn't move the files myself

I can create new files, but I don't have a "move/rename" tool in this
session — only read/write. Re-typing multi-thousand-line HTML/Python files
byte-for-byte to "move" them risks silent corruption, so instead: every
code change needed for the split (CORS allowlist, cross-site session
cookies, `config.js`-driven API URL, removing Flask's HTML routes, deploy
configs) is **already done** in the files at their current location. All
that's left is physically relocating them, which `git mv` does safely and
instantly with zero risk of transcription errors. Run this once from the
repo root:

```bash
mkdir frontend backend
git mv index.html supralotto-admin.html oauth-complete.html config.js frontend/
git mv app.py requirements.txt Procfile runtime.txt railway.json .env.example storage memory google_sheets config backend/
```

(`render.yaml` stays at the repo root — Render's Blueprint deploy looks for
it there and uses `rootDir: backend` internally to find the app.)

Also move `supralotto-ph.html` and `index/` into `frontend/` if you're
still using them — they weren't touched in this refactor but belong with
the other static files:
```bash
git mv supralotto-ph.html frontend/
git mv index frontend/legacy-index
```

After moving, double check `frontend/config.js` and `frontend/index.html` /
`frontend/supralotto-admin.html` still reference `./config.js` (a relative
path — works from any folder as long as they're siblings, which `git mv`
into the same `frontend/` folder preserves).

## Part 1 — Deploy the backend (Render or Railway)

### Render (recommended — has a free tier + easy persistent disk)

1. Push this repo to GitHub (see bottom of this doc).
2. [dashboard.render.com](https://dashboard.render.com) → New → Blueprint →
   connect your repo. Render reads `render.yaml` automatically.
3. Fill in the environment variables Render prompts for (all the
   `sync: false` ones in `render.yaml`):
   ```
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   GOOGLE_REDIRECT_URI=https://supralotto-api.onrender.com/auth/google/callback
   TOKEN_ENCRYPTION_KEY=...      # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   SESSION_SECRET=...            # python -c "import uuid; print(uuid.uuid4().hex*2)"
   APP_BASE_URL=https://supralotto-api.onrender.com
   FRONTEND_URL=https://supralotto.pages.dev
   ALLOWED_ORIGINS=https://supralotto.pages.dev
   ```
4. Deploy. Render builds from `backend/` (per `rootDir` in `render.yaml`)
   and starts `gunicorn app:app`.
5. In Google Cloud Console, add `https://supralotto-api.onrender.com/auth/google/callback`
   to the OAuth client's Authorized redirect URIs (alongside the localhost
   one you already have for local dev).
6. Note the persistent disk in `render.yaml` (`backend/storage`) — without
   it, Render's free-tier filesystem is **ephemeral** and your Excel/SQLite
   files disappear on every redeploy/restart. The disk config keeps them.
   Render's free plan does not include persistent disks — you'll need at
   least the Starter plan for `storage/` data to survive restarts. For pure
   testing this is fine to skip; for real use, budget for it.

### Railway (alternative)

1. [railway.app](https://railway.app) → New Project → Deploy from GitHub repo.
2. Set the service's root directory to `backend/` in Settings.
3. Railway auto-detects `railway.json` for the start command.
4. Add the same environment variables listed above in Railway's Variables tab.
5. Railway volumes: attach a volume mounted at `backend/storage` the same
   way as Render's disk, for the same persistence reason.

### Local backend testing (do this before deploying)

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env   # fill in GOOGLE_CLIENT_ID/SECRET at minimum
python app.py
```
Visit `http://127.0.0.1:5000/` — you should get `{"service":"SupraLotto API","status":"running",...}`, not HTML. That confirms the backend is now API-only.

## Part 2 — Deploy the frontend (Cloudflare Pages)

1. Edit `frontend/config.js` and set the backend URL:
   ```js
   window.SUPRALOTTO_API_BASE = "https://supralotto-api.onrender.com";
   ```
2. Push to GitHub.
3. [dash.cloudflare.com](https://dash.cloudflare.com) → Workers & Pages →
   Create → Pages → Connect to Git → select this repo.
4. Build settings:
   - **Framework preset:** None
   - **Build command:** *(leave empty — these are plain static files)*
   - **Build output directory:** `frontend`
5. Deploy. Cloudflare gives you a URL like `https://supralotto.pages.dev`.
6. Go back to your Render/Railway env vars and set `FRONTEND_URL` and
   `ALLOWED_ORIGINS` to that exact Pages URL, then redeploy the backend so
   CORS and the OAuth redirect both point at the real frontend.

### Local frontend testing

Any static file server works, e.g.:
```bash
cd frontend
python -m http.server 8788
```
Visit `http://127.0.0.1:8788/` — this matches the default `ALLOWED_ORIGINS`
in `.env.example`, so local frontend ↔ local backend works out of the box.

## Environment variable summary

| Variable | Set where | Example |
|---|---|---|
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Backend host | from Google Cloud Console |
| `GOOGLE_REDIRECT_URI` | Backend host | `https://supralotto-api.onrender.com/auth/google/callback` |
| `TOKEN_ENCRYPTION_KEY` | Backend host | random Fernet key |
| `SESSION_SECRET` | Backend host | random string |
| `APP_BASE_URL` | Backend host | the backend's OWN public URL (triggers Secure cookies) |
| `FRONTEND_URL` | Backend host | the Cloudflare Pages URL |
| `ALLOWED_ORIGINS` | Backend host | the Cloudflare Pages URL (comma-separated if more than one) |
| `window.SUPRALOTTO_API_BASE` | `frontend/config.js` | the backend's public URL |

## What changed vs. the previous single-process setup

- Flask no longer serves `index.html` / `supralotto-admin.html` (`/` now
  returns a small JSON status object, not HTML).
- `CORS(app, origins=[...])` replaced the previous same-origin assumption —
  now an explicit allowlist from `ALLOWED_ORIGINS`, required because
  credentialed (cookie) requests can't use a wildcard origin.
- Session cookie is `SameSite=None; Secure=True` in production (cross-site
  by design now) vs `SameSite=Lax` for same-machine local dev.
- The Google OAuth callback redirects the browser to
  `{FRONTEND_URL}/oauth-complete.html` instead of rendering HTML directly
  from Flask, since the backend has no business serving pages anymore.
- `frontend/config.js` replaces every hardcoded `http://127.0.0.1:5000` in
  the HTML/JS — one line to change per environment instead of editing code.
- None of `storage/`, `memory/`, or `google_sheets/` internals changed —
  same Excel engine, same SQLite AI Memory, same per-user OAuth logic, only
  reachable now over a real network boundary instead of same-process calls.

## Known limitations of this split

- **Single gunicorn worker** (`--workers 1` in the Procfile): the in-memory
  OAuth `state` dictionary in `google_sheets/oauth_manager.py` isn't shared
  across processes. Scaling to multiple workers/dynos later requires moving
  that state into Redis or the session itself — noted here so it isn't a
  silent bug if you bump worker count.
- **Ephemeral disk on free hosting tiers** — see the Render disk note above.
  Excel/SQLite files need a persistent volume in production or they reset
  on every deploy/restart.
- Not executed/tested this session (sandbox VM unavailable) — reviewed by
  hand. Please run both the local backend and local frontend per the
  testing steps above, then do one real Cloudflare Pages + Render deploy,
  before considering this production-ready.

## Committing and pushing

```bash
git status               # confirm .env, storage/oauth/, storage/memory/ etc. are NOT listed
git add .
git commit -m "Split deployment: static frontend (Cloudflare Pages) + Flask REST API backend (Render/Railway)"
git push origin main
```
