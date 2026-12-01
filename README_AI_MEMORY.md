# SupraLotto — Local AI Memory Container & Pattern Intelligence

Adds a local, free "memory" layer on top of the Excel storage system
(see `README_EXCEL_STORAGE.md`). It compares predictions against actual
results, tracks recurring statistical patterns, scores strategy
performance over time, and produces **Intelligent Picks**.

**No paid vector database, paid AI API, Firebase, Supabase, or cloud
memory service is used.** Everything runs locally in SQLite
(`storage/memory/memory.db`) plus plain JSON snapshot files.

> ⚠️ **Disclaimer (shown throughout the admin panel):** Intelligent Picks
> are generated from historical frequency, statistical trends, and past
> prediction performance. Random games cannot be predicted with
> certainty, and no result or winning outcome is guaranteed.

## Architecture

```
Excel Files (lotto_results.xlsx, color_games_results.xlsx)
    ↓
Result Synchronizer      memory/synchronizer.py
    ↓
SQLite Memory Container  storage/memory/memory.db
    ↓
Pattern Analyzer         memory/lotto_analyzer.py, memory/color_game_analyzer.py
    ↓
Strategy Scoring Engine  memory/strategy_engine.py, memory/performance_tracker.py
    ↓
Intelligent Pick Generator  memory/intelligent_pick_engine.py
    ↓
Prediction Evaluation    memory/prediction_evaluator.py
    ↓
Updated Memory & Performance Scores (loops back into the Strategy Scoring Engine)
```

Excel stays the official, human-readable store and export format. SQLite
is the local, rebuildable memory/pattern layer. JSON files are portable
configuration and snapshots.

## Files created

```
supralotto-app/
├── config/
│   └── pattern_engine.json          # rolling windows, thresholds, feature toggles
├── memory/
│   ├── __init__.py
│   ├── database.py                  # SQLite connection, learning_events, JSON snapshot helpers
│   ├── schema.py                    # full DDL for all memory tables + indexes
│   ├── config.py                    # loads/caches config/pattern_engine.json
│   ├── data_quality.py              # Data Quality Score (0-100) for Lotto & Color Game rows
│   ├── feature_engineering.py       # shared number/sequence math helpers
│   ├── synchronizer.py              # Excel -> SQLite sync (idempotent, checksum/record-id based)
│   ├── lotto_analyzer.py            # per-game number & combination statistics + rebuild
│   ├── color_game_analyzer.py       # per-platform/game color/sequence statistics + rebuild
│   ├── strategy_engine.py           # 7 Lotto strategies + 4 Color Game strategies
│   ├── intelligent_pick_engine.py   # weighted ensemble pick generator, modes, disclaimer
│   ├── prediction_evaluator.py      # evaluates Pending predictions against new results
│   ├── performance_tracker.py       # rolling accuracy + performance_score per strategy
│   ├── model_registry.py            # model_versions table helpers
│   ├── backup_manager.py            # memory.db backup/restore + JSON snapshot
│   └── memory_rebuilder.py          # full rebuild: backup → resync → recalc → validate
└── storage/memory/                  # created at runtime: memory.db, *.json, backups/, logs/
```

## Files modified

- `app.py` — added ~20 new `/api/memory/*` routes; `import memory as mem`; startup now also
  calls `mem.initialize_memory_container()` and registers an initial model version.
- `supralotto-admin.html` — new sidebar entry **AI Memory & Patterns**, one panel with 10
  internal tabs (Overview, Lotto Analytics, Color Analytics, Intelligent Picks, Prediction
  History, Strategy Performance, Learning Logs, Model Versions, Memory Backup/Rebuild, Data
  Quality) and the JS that calls the new routes.
- `.gitignore` — added `storage/memory/` (the SQLite DB and its JSON snapshots are local,
  regenerable data — not committed).

Nothing was deleted. See **Migration Map** below for what already existed.

## Migration Map (legacy audit)

`index.html` (the customer-facing app) contains real client-side JS pattern logic:
`getHotColdDue()`, `weightedSample()`, `computeAiScores()`, `getTripleFreq()`,
`getDoubleFreq()`. It computes hot/cold/due numbers and color-game scores from in-browser
arrays (`savedPicks`, `cgHistory`) that only live in that page's memory and reset on reload
— there is no backend, no file, and no Python anywhere in the repo before this change.

| Legacy Function | Original File | New Module | New Strategy Name | Compatibility | Changes Made |
|---|---|---|---|---|---|
| `getHotColdDue()` | index.html (JS) | `memory/lotto_analyzer.py` | *(feeds all Lotto strategies)* | Concept reused, not code | Rebuilt in Python against persistent SQLite instead of in-browser arrays |
| `weightedSample()` | index.html (JS) | `memory/strategy_engine.py` | `Hot and Cold Balance Strategy` | Concept reused, not code | Weighted mixing re-implemented as an explainable, versioned Python strategy |
| `computeAiScores()` | index.html (JS) | `memory/color_game_analyzer.py` + `memory/strategy_engine.py` | `Frequency Strategy`, `Transition Strategy` | Concept reused, not code | Split into a persistent frequency/sequence analyzer plus two independent scored strategies |
| `getTripleFreq()` / `getDoubleFreq()` | index.html (JS) | `memory/color_game_analyzer.py` (`_rebuild_transitions`) | *(feeds Transition Strategy)* | Concept reused, not code | Generalized into n-length sequence → successor transition tracking |

`index.html`'s JS was **not modified or removed** — it still works standalone as a demo. The
new Python strategies are separately named, separately versioned (`_v1` suffix), and can
be compared against a `Random Control Strategy` baseline built into both engines.

## SQLite schema (summary)

10 tables, each scoped to exactly one memory domain — Lotto stats never mix with Color
Game stats, and different games/platforms are never merged unless
`config/pattern_engine.json → enable_cross_platform_analysis` is set true (default false):

`lotto_result_memory`, `lotto_number_statistics`, `lotto_combination_statistics`,
`color_game_result_memory`, `color_game_sequence_statistics`, `prediction_memory`,
`strategy_performance`, `learning_events`, `model_versions`, `sync_checkpoints`.

Full column lists are in `memory/schema.py`.

## Strategy list

**Lotto** (`memory/strategy_engine.py`): Frequency Balance, Recent Trend, Hot and Cold
Balance, Overdue Number, Pair Frequency, Odd Even Balance, Random Diversity (baseline).

**Color Games**: Frequency, Transition, Streak Reversal, Random Control (baseline).

Each strategy returns `suggested_pick`, `statistical_basis`, `confidence_score`,
`data_sample_size`, `risk_level`, `reasoning_summary`. Modes (`conservative` /
`balanced` / `experimental`) select which subset of strategies run.

## Intelligent Pick scoring logic

1. Run every strategy in the selected mode's tier against the current pattern snapshot.
2. Look up each strategy's `performance_score` from `strategy_performance` (new/unproven
   strategies start at a neutral weight of 10).
3. Numbers/colors get weighted votes = `strategy.confidence_score-informed pick × strategy weight`.
4. Final pick = top-voted numbers/color. Final confidence = weighted average of each
   strategy's confidence, capped at `config['maximum_displayed_confidence']` (85 by default).
5. The pick, strategy combination, sample size, and disclaimer are saved to
   `prediction_memory` (status `Pending`) and appended to
   `storage/memory/intelligent_pick_history.json` — win or lose, nothing is filtered out.
6. `evaluate_pending_predictions()` later fills in `actual_values` / `result_status` /
   `match_count` without ever rewriting the original prediction fields (no hindsight bias).
7. Each evaluation feeds `update_strategy_performance()`, which recalculates rolling
   10/30/100 accuracy and `performance_score` — closing the loop back into step 2 for the
   next pick.

No strategy can reach 100% confidence, and the UI explicitly labels the score as "internal
pattern agreement, not the true probability of winning."

## Setup & run

Same backend as the Excel storage system — no new dependencies (SQLite is part of Python's
standard library):

```
pip install -r requirements.txt
python app.py
```

On startup this also creates `storage/memory/memory.db` (all 10 tables) and registers an
initial model version if none exists. Open `supralotto-admin.html` and go to **AI Memory &
Patterns** in the sidebar.

**Typical first-time flow in the admin panel:**
1. AI Memory & Patterns → Overview → **Sync Excel → Memory & Refresh** (pulls your saved
   Lotto/Color Game results into SQLite).
2. Lotto Analytics tab → pick a game → **Rebuild Stats** → **Load Analytics**.
3. Color Analytics tab → enter platform + game → **Rebuild Stats** → **Load Analytics**.
4. Intelligent Picks tab → generate a Lotto or Color Game pick.
5. After you save the *actual* result for that draw/round in Excel (Lotto Results / Color
   Games Results panel) and re-sync, go to Prediction History → **Evaluate Pending
   Predictions** to score it.

## Test results

The sandbox environment used to build this could not execute Python this session (VM
unavailable), so the modules were reviewed by hand rather than run automatically —
duplicate-safe sync logic, row-deletion/sort ordering, gap/streak math, ensemble vote
tallying, and import order were traced line by line, but there is no substitute for
running it. Please run the checklist below after `python app.py` and let me know what
breaks — I'll fix it directly.

**Testing checklist:**
- [ ] `python app.py` starts, prints no traceback, and creates `storage/memory/memory.db`
- [ ] `GET /api/memory/validate` returns `"ok": true` with no missing tables
- [ ] `POST /api/memory/sync` reports `inserted` counts matching your saved Excel rows
- [ ] Running sync twice in a row reports `inserted: 0` the second time (duplicate prevention)
- [ ] `POST /api/memory/lotto/rebuild/6-45` (or any game you have data for) completes and
      `GET /api/memory/lotto/patterns/6-45` returns non-empty hot/cold/overdue lists once you
      have 30+ draws (below `minimum_records_required`, expect thin/empty results — this is
      by design, not a bug)
- [ ] Generating a Lotto Intelligent Pick returns a pick, confidence ≤ 85, and a
      `prediction_id`; check `prediction_memory` gained a `Pending` row
- [ ] Saving the real result for that draw, re-syncing, then calling
      `POST /api/memory/evaluate` flips that prediction to Correct/Incorrect/Partial Match
      and the original `predicted_values`/`confidence_score` are unchanged
- [ ] `strategy_performance` gains/updates a row after the first evaluation
- [ ] Memory Backup tab creates a `memory_backup_<timestamp>.db` file
- [ ] Memory Rebuild completes, still shows all prior Lotto/Color Game rows and prediction
      history afterward (nothing deleted), and returns `validation_report.ok: true`
- [ ] Corrupt/rename `memory.db` mid-run → next request should raise a clear error, not a
      silent crash (any `sqlite3.DatabaseError` bubbles up as a 500 with a message)
- [ ] Deleting/renaming `lotto_results.xlsx` before calling `/api/memory/sync` → sync should
      report 0 records for Lotto rather than crashing (openpyxl's `load_workbook` on a
      missing path is guarded by `storage/excel_manager.py`'s existing checks)

## Known limitations

- Digit-based games (2D/3D/4D/6D Lotto) don't get number-level hot/cold/overdue stats
  (there's no fixed "1–N pool" the way there is for 6-ball games); combination-level stats
  (odd/even, sum, repeats) still apply. Intelligent Picks for these games will be sparse
  until digit-specific strategies are added.
- Strategies are explainable statistics only — no machine learning is active
  (`enable_machine_learning: false` in config). Turning it on later requires adding a model
  with documented features, train/test split, and a comparison against the
  `Random Control`/`Random Diversity` baseline strategies already built in, per the spec.
- Prediction evaluation matches a Pending prediction to the *next* draw/round for that
  game/platform after it was generated. If you backfill results out of order, evaluate
  right after each sync to avoid mismatches.
- Not executed/tested in this session due to sandbox unavailability — see checklist above.

## Sync to GitHub

Same repo, same branch as before. `storage/memory/` is gitignored (regenerable local data),
so only the code is pushed:

```
git add .
git commit -m "Add local SQLite AI Memory Container and Pattern Intelligence engine"
git push origin main
```

Anyone pulling the repo fresh gets an empty memory container that rebuilds itself the first
time they run `python app.py` and sync — same as the Excel workbooks.
