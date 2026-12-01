# SupraLotto — Local Excel Storage (No Paid DB / No Cloud)

This adds a free, local, file-based results store to the existing
`supralotto-app` repo. All Lotto results, Color Games results, and legacy
imported data are saved as Excel (.xlsx) files using `openpyxl`. No paid
database, Firebase, Supabase, or paid API is used anywhere.

## What was added

```
supralotto-app/
├── app.py                              # NEW — local Flask API the admin panel calls
├── requirements.txt                    # NEW — openpyxl, Flask, flask-cors, Werkzeug
├── storage/                            # NEW — Python package + Excel data folder (spec's "/storage")
│   ├── __init__.py
│   ├── excel_manager.py                # safe read/write engine (locking, backups, recovery)
│   ├── lotto_excel_storage.py          # Lotto CRUD -> lotto_results.xlsx
│   ├── color_games_excel_storage.py    # Color Games + Prediction CRUD -> color_games_results.xlsx
│   ├── legacy_excel_importer.py        # import legacy .xlsx/.csv/.json -> legacy_results.xlsx
│   ├── backup_manager.py               # backup/restore workbooks
│   ├── lotto_results.xlsx              # created on first run
│   ├── color_games_results.xlsx        # created on first run
│   ├── legacy_results.xlsx             # created on first run
│   ├── backups/                        # timestamped workbook backups
│   ├── recovery/                       # auto-saved payloads if a write ever fails
│   ├── exports/                        # filtered CSV/XLSX exports from the admin panel
│   └── logs/storage.log                # append-only operation log
└── supralotto-admin.html               # UPDATED — new sidebar sections + JS wired to app.py
```

Nothing existing was deleted. `supralotto-admin.html`, `index.html`,
`supralotto-ph.html`, and `index/` are untouched except for the additions
inside `supralotto-admin.html` (new nav links, new panels, new JS
functions, all clearly marked with comments).

## Why a backend was needed

`supralotto-admin.html` was a static, frontend-only mock (no localStorage,
no persistence). Browsers cannot write local .xlsx files directly, so
`app.py` (Flask) runs locally on your machine and does the actual
openpyxl reads/writes. The admin panel calls it over `http://127.0.0.1:5000`.

## Setup instructions

1. Install Python 3.10+ if you don't have it.
2. Open a terminal in the `supralotto-app` folder (where `app.py` lives).
3. Install dependencies:
   ```
   pip install -r requirements.txt
   ```

## How to run (deploy locally)

1. Start the Excel backend:
   ```
   python app.py
   ```
   This automatically creates `/storage` with all three workbooks and every
   required worksheet/header on first launch (`initialize_excel_storage()`
   runs at startup). The server listens on `http://127.0.0.1:5000`.
2. Open `supralotto-admin.html` in your browser (double-click it, or serve
   it with any static server). Log in with the existing demo admin
   credentials already in the file (`ADMIN001` / `SupraLotto2026`).
3. In the sidebar, use the new **Excel Results Storage** section: Lotto
   Results, Color Games Results, Prediction History, Legacy Import, Excel
   Backups, Export & Download.
4. Keep `python app.py` running in the background while you use the admin
   panel. Closing the terminal stops the API (the Excel files themselves
   are unaffected — they're just files on disk).

To stop the server: `Ctrl+C` in the terminal running `app.py`.

## Deploy to GitHub

This repo is already connected to `https://github.com/gibprecones/supralotto-app.git`
on branch `main`. The `.gitignore` was updated so your actual Excel data
(`storage/*.xlsx`, `storage/backups/`, `storage/recovery/`, `storage/exports/`,
`storage/logs/`, `storage/uploads/`) is never pushed — only the code that
generates it. Each machine builds its own local `/storage` the first time
`app.py` runs.

**Push these changes:**
```
cd path\to\supralotto-app
git add .
git commit -m "Add local Excel storage backend for Lotto and Color Games results"
git push origin main
```

**Pull/deploy on another machine (or after a teammate pushes):**
```
git clone https://github.com/gibprecones/supralotto-app.git
cd supralotto-app
pip install -r requirements.txt
python app.py
```
Then open `supralotto-admin.html` in a browser on that machine. Because the
`.xlsx` files are gitignored, a fresh clone starts with empty (header-only)
workbooks — copy your `storage/*.xlsx` files over manually (or restore from
a backup in `storage/backups/`) if you need to carry historical records to
the new machine.

**If you ever change storage/ or app.py again**, repeat the add/commit/push
steps above. If you get a merge conflict on `supralotto-admin.html`, resolve
it in your editor, then `git add supralotto-admin.html && git commit` before
pushing.

**Note:** GitHub Pages (or any static host) can serve the HTML files, but
`app.py` will not run there — GitHub Pages only serves static files. The
Flask backend must run locally on whichever machine is entering results,
since it's the only thing allowed to write to the local Excel files by
design (no cloud/paid backend per your requirements).

## Testing checklist

- [ ] `python app.py` starts without errors and prints "SupraLotto Excel
      backend starting on http://127.0.0.1:5000"
- [ ] `storage/lotto_results.xlsx` exists with 13 worksheets (one per game)
      after first run
- [ ] `storage/color_games_results.xlsx` exists with 5 worksheets (4 result
      types + Prediction History)
- [ ] `storage/legacy_results.xlsx` exists with 4 worksheets
- [ ] Adding a Lotto result in the admin panel appends a row and it appears
      after clicking Refresh
- [ ] Submitting the same Game Name + Draw Date + Draw Time + Winning
      Combination twice shows a "Duplicate result" error and does not add
      a second row
- [ ] Winning Combination values keep leading zeros (e.g. "01-02-03")
      when the .xlsx is opened directly in Excel
- [ ] Adding a Color Game result works the same way, prevented from
      duplicating on Platform + Game Name + Round ID
- [ ] Logging a prediction appears in Prediction History with
      Prediction Result = "Pending"
- [ ] Deleting a record sets Status to "Deleted" (soft delete) — the row
      is still present in the .xlsx, not removed
- [ ] Legacy Import: upload a sample .csv/.xlsx/.json, confirm rows land
      in `Legacy Lotto Results` or `Legacy Color Game Results`, and a row
      appears in `Migration Logs`
- [ ] Excel Backups: "Backup Now" creates a file named like
      `lotto_results_backup_2026-07-14_193000.xlsx` in `storage/backups/`
- [ ] Restore requires the confirmation dialog and creates a safety backup
      of the current file before overwriting it
- [ ] Export & Download produces a working .xlsx/.csv with only the
      filtered rows
- [ ] Opening a workbook in Excel while the admin panel tries to save to
      it returns a clear "file is open in Excel" error instead of crashing

## How Lotto, Color Games, and Legacy stay separated

- **Three separate workbooks** (`lotto_results.xlsx`,
  `color_games_results.xlsx`, `legacy_results.xlsx`) — never merged into
  one file.
- **Three separate Python modules** (`lotto_excel_storage.py`,
  `color_games_excel_storage.py`, `legacy_excel_importer.py`), each only
  ever opens its own workbook.
- **Separate API routes** (`/api/lotto/...`, `/api/color-games/...`,
  `/api/legacy/...`) and **separate admin panel sections** in the sidebar,
  so an admin can never accidentally file a Lotto draw as a Color Game
  round or vice versa.
- Legacy data is only ever *copied* into the legacy workbook by default.
  It's only pushed into the live Lotto/Color Games workbooks if the admin
  explicitly checks "Also migrate recognizable rows," and even then it
  goes through the same duplicate-checked `save_lotto_result` /
  `save_color_game_result` functions used by manual entry.

## Notes on predictions

Per the spec, `Prediction History` is presented purely as historical
pattern-analysis logging (Correct / Incorrect / Pending / Cancelled). The
admin panel and API never claim predictions guarantee a result.
