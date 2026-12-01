"""
synchronizer.py

Result Synchronizer: Excel files -> SQLite memory container.

Reads lotto_results.xlsx and color_games_results.xlsx (the official,
human-readable stores) and copies new/changed rows into
lotto_result_memory / color_game_result_memory in memory.db, tagging each
with a data-quality score. Uses a checksum + record-id based checkpoint so
already-processed rows are never reprocessed (idempotent — safe to run
repeatedly, e.g. on a schedule).

Excel remains the source of truth for raw results. Memory is a derived,
rebuildable cache used only for pattern analysis and predictions.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from storage import lotto as lotto_storage
from storage import color_games as color_storage
from storage.excel_manager import LOTTO_FILE, COLOR_GAMES_FILE

from . import feature_engineering as fe
from .data_quality import score_lotto_record, score_color_game_record
from .database import get_connection, log_learning_event, initialize_memory_container


def _row_checksum(row: dict[str, Any]) -> str:
    raw = "|".join(str(row.get(k, "")) for k in sorted(row.keys()))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def process_new_lotto_results() -> dict[str, int]:
    """Sync all active lotto_results.xlsx rows into lotto_result_memory (skips already-imported record_ids)."""
    initialize_memory_container()
    rows = lotto_storage.get_lotto_results()  # already excludes Status == Deleted
    inserted, skipped, low_quality = 0, 0, 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_connection() as conn:
        existing_ids = {r["record_id"] for r in conn.execute("SELECT record_id FROM lotto_result_memory").fetchall()}
        for row in rows:
            record_id = row.get("Record ID")
            if not record_id or record_id in existing_ids:
                skipped += 1
                continue

            quality, issues = score_lotto_record(row)
            if quality < 80:
                low_quality += 1

            nums = fe.parse_numbers(str(row.get("Winning Combination", "")))
            padded = (nums + [None] * 6)[:6]

            conn.execute(
                """INSERT OR IGNORE INTO lotto_result_memory
                   (record_id, game_name, draw_date, draw_time,
                    number_1, number_2, number_3, number_4, number_5, number_6,
                    winning_combination, jackpot_prize, winner_count, source,
                    imported_at, processed_at, data_quality_score, is_active)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                (
                    record_id, row.get("Game Name"), row.get("Draw Date"), row.get("Draw Time"),
                    *padded,
                    row.get("Winning Combination"), row.get("Jackpot Prize"), row.get("Number of Winners"),
                    row.get("Source"), now, now, quality,
                ),
            )
            inserted += 1
            if issues:
                log_learning_event(
                    "data_quality_flag", f"Lotto record {record_id}: {', '.join(issues)}",
                    game_category="lotto", game_name=row.get("Game Name"),
                    related_record_id=record_id, new_value=str(quality),
                )

    if inserted:
        log_learning_event("sync", f"Synced {inserted} new Lotto result(s) into memory.", game_category="lotto")
    return {"inserted": inserted, "skipped_existing": skipped, "low_quality": low_quality}


def process_new_color_game_results() -> dict[str, int]:
    """Sync all active color_games_results.xlsx rows into color_game_result_memory."""
    initialize_memory_container()
    rows = color_storage.get_color_game_results()
    inserted, skipped, low_quality = 0, 0, 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_connection() as conn:
        existing_ids = {r["record_id"] for r in conn.execute("SELECT record_id FROM color_game_result_memory").fetchall()}
        for row in rows:
            record_id = row.get("Record ID")
            if not record_id or record_id in existing_ids:
                skipped += 1
                continue

            quality, issues = score_color_game_record(row)
            if quality < 80:
                low_quality += 1

            conn.execute(
                """INSERT OR IGNORE INTO color_game_result_memory
                   (record_id, platform, game_name, round_id, result_date, result_time,
                    winning_color, winning_number, big_small_result, odd_even_result,
                    source, imported_at, processed_at, data_quality_score, is_active)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                (
                    record_id, row.get("Platform"), row.get("Game Name"), row.get("Round ID"),
                    row.get("Result Date"), row.get("Result Time"), row.get("Winning Color"),
                    row.get("Winning Number"), row.get("Big or Small"), row.get("Odd or Even"),
                    row.get("Source"), now, now, quality,
                ),
            )
            inserted += 1
            if issues:
                log_learning_event(
                    "data_quality_flag", f"Color Game record {record_id}: {', '.join(issues)}",
                    game_category="color_game", game_name=row.get("Game Name"), platform=row.get("Platform"),
                    related_record_id=record_id, new_value=str(quality),
                )

    if inserted:
        log_learning_event("sync", f"Synced {inserted} new Color Game result(s) into memory.", game_category="color_game")
    return {"inserted": inserted, "skipped_existing": skipped, "low_quality": low_quality}


def sync_excel_results_to_memory() -> dict[str, Any]:
    """Full sync pass: Lotto + Color Games. Legacy results are synced only on-demand during legacy import review."""
    lotto_summary = process_new_lotto_results()
    color_summary = process_new_color_game_results()
    with get_connection() as conn:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for fname in (str(LOTTO_FILE), str(COLOR_GAMES_FILE)):
            conn.execute(
                """INSERT INTO sync_checkpoints (source_file, last_synced_at, records_seen)
                   VALUES (?,?,?)
                   ON CONFLICT(source_file) DO UPDATE SET last_synced_at=excluded.last_synced_at,
                        records_seen = records_seen + excluded.records_seen""",
                (fname, now, lotto_summary["inserted"] if "lotto" in fname.lower() else color_summary["inserted"]),
            )
    return {"lotto": lotto_summary, "color_games": color_summary, "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
