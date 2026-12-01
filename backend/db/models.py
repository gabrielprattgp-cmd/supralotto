"""
backend/db/models.py

SQLAlchemy ORM models — the new source of truth, replacing the openpyxl
Excel workbooks (storage/*.xlsx) and the second SQLite DB (google_sheets/db.py,
storage/oauth/app.db) with ONE schema in Neon PostgreSQL (or SQLite locally).

Column choices deliberately mirror the existing Excel headers / google_sheets
db.py table columns 1:1 wherever a field already existed, so the
Excel -> DB migration (excel_migration.py) and the existing frontend
payloads (which send these exact field names) need no translation beyond
the repository/service layer's dict <-> model mapping.

All tables use a String `id` primary key (not autoincrement int) so IDs
generated before this migration (e.g. "CLR-20260715120000-ab12cd", the
existing Google Sheets connection_id/record_id uuids) can be imported
verbatim without collision or renumbering.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text,
    UniqueConstraint, Index, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


def _uuid() -> str:
    return str(uuid.uuid4())


# --------------------------------------------------------------------------
# Users — canonical identity (see backend/google_sheets/session_manager.py
# for how user_id/public_user_id is derived; this table is the DB-backed
# replacement for google_sheets/db.py's `users` table).
# --------------------------------------------------------------------------

class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    public_user_id: Mapped[Optional[str]] = mapped_column(String(16), unique=True, nullable=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    color_game_results = relationship("ColorGameResult", back_populates="user", cascade="all, delete-orphan")
    lotto_results = relationship("LottoResult", back_populates="user", cascade="all, delete-orphan")


# --------------------------------------------------------------------------
# ColorGameResults — replaces storage/color_games_excel_storage.py's
# RESULT_HEADERS rows (Color Game Results / Big Small Results / Odd Even
# Results / Number Results sheets, distinguished here by `result_category`
# instead of separate worksheets).
# --------------------------------------------------------------------------

class ColorGameResult(Base):
    __tablename__ = "color_game_results"
    __table_args__ = (
        UniqueConstraint("platform", "game_name", "round_id", name="uq_color_game_round"),
        Index("ix_color_game_user_date", "user_id", "result_date"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)  # "Record ID"
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=True, index=True)
    platform: Mapped[str] = mapped_column(String(64), nullable=False)
    game_name: Mapped[str] = mapped_column(String(64), nullable=False)
    round_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    result_category: Mapped[str] = mapped_column(String(32), nullable=False, default="Color Game Results")
    result_date: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # kept as text "YYYY-MM-DD" for exact Excel round-trip
    result_time: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # "HH:MM:SS"
    winning_color: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    winning_number: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    big_or_small: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    odd_or_even: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    dice_1: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    dice_2: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    dice_3: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    result_combination: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    source: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="Active")  # Active | Deleted
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ai_pick_1: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    ai_pick_2: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    ai_pick_3: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    match_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    result_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # Win | No Match
    streak_color: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    strategy: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    confidence: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    date_saved: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_updated: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="color_game_results")


# --------------------------------------------------------------------------
# LottoResults — replaces storage/lotto_excel_storage.py's LOTTO_RESULTS rows.
# --------------------------------------------------------------------------

class LottoResult(Base):
    __tablename__ = "lotto_results"
    __table_args__ = (
        UniqueConstraint("game_name", "draw_date", "draw_time", name="uq_lotto_draw"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)  # "Record ID"
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=True, index=True)
    game_name: Mapped[str] = mapped_column(String(64), nullable=False)
    draw_date: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    draw_time: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    winning_combination: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    jackpot_prize: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    number_of_winners: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    source: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="Active")
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    checksum: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    date_saved: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_updated: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="lotto_results")


# --------------------------------------------------------------------------
# PredictionHistory — replaces PREDICTION_HEADERS rows (color_games_excel_
# storage.py's "Prediction History" sheet).
# --------------------------------------------------------------------------

class PredictionHistory(Base):
    __tablename__ = "prediction_history"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)  # "Prediction ID"
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=True, index=True)
    prediction_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    platform: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    game_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    target_draw_or_round: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    prediction_date: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    prediction_time: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    predicted_values: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    actual_values: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    strategy_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    strategy_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    original_confidence_score: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    match_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    evaluation_result: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    model_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    date_evaluated: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --------------------------------------------------------------------------
# IntelligentPickHistory — same shape as PredictionHistory but distinct
# table (kept separate per spec's explicit model list, rather than reusing
# PredictionHistory with a type flag).
# --------------------------------------------------------------------------

class IntelligentPickHistory(Base):
    __tablename__ = "intelligent_pick_history"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=True, index=True)
    platform: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    game_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    picks: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # comma-joined colors/numbers
    source: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # streak | ai
    strategy: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    confidence: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    generated_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    evaluated_against_record_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --------------------------------------------------------------------------
# PatternStatistics — replaces worksheet_manager.PATTERN_SUMMARY_HEADERS.
# --------------------------------------------------------------------------

class PatternStatistics(Base):
    __tablename__ = "pattern_statistics"
    __table_args__ = (
        UniqueConstraint("user_id", "game_category", "platform", "game_name", "pattern_type", "pattern_value",
                          name="uq_pattern_stat"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=True, index=True)
    game_category: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    platform: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    game_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pattern_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pattern_value: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    sample_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    occurrence_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rolling_window: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    calculated_score: Mapped[Optional[float]] = mapped_column(Numeric, nullable=True)
    first_observed: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_observed: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_updated: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    model_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --------------------------------------------------------------------------
# MemoryContainer — replaces memory/memory.db's lotto_result_memory /
# color_game_result_memory rows in a unified table (kept generic so both
# game categories share one schema, `game_category` distinguishes them —
# see memory/schema.py for the source shape being consolidated here).
# --------------------------------------------------------------------------

class MemoryContainer(Base):
    __tablename__ = "memory_container"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=True, index=True)
    game_category: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # lotto | color_game
    source_record_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payload: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    data_quality_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    imported_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --------------------------------------------------------------------------
# GoogleConnections — replaces google_sheets/db.py's `google_connections`
# table 1:1 (same columns; encrypted token blobs stored as-is, still
# encrypted at the application layer via google_sheets/crypto.py — this
# migration does not change what's encrypted, only where the row lives).
# --------------------------------------------------------------------------

class GoogleConnection(Base):
    __tablename__ = "google_connections"

    connection_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=False, unique=True)
    google_account_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    google_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    google_display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    google_profile_picture: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    encrypted_access_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    token_expiry: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    granted_scopes: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    connection_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_connected")
    connected_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_refreshed_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


# --------------------------------------------------------------------------
# GoogleSpreadsheets — replaces google_sheets/db.py's `user_spreadsheets`.
# --------------------------------------------------------------------------

class GoogleSpreadsheet(Base):
    __tablename__ = "google_spreadsheets"
    __table_args__ = (
        UniqueConstraint("user_id", "spreadsheet_type", name="uq_user_spreadsheet_type"),
    )

    record_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=False)
    spreadsheet_type: Mapped[str] = mapped_column(String(32), nullable=False, default="single")
    spreadsheet_id: Mapped[str] = mapped_column(String(128), nullable=False)
    spreadsheet_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    spreadsheet_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    owner_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    connection_status: Mapped[str] = mapped_column(String(32), nullable=False, default="connected")
    created_by_app: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_validated_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_synced_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


# --------------------------------------------------------------------------
# SyncQueue — replaces google_sheets/db.py's `sync_queue` (durable retry
# queue for backgrounded Google Sheets syncs).
# --------------------------------------------------------------------------

class SyncQueueItem(Base):
    __tablename__ = "sync_queue"

    queue_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=False, index=True)
    record_id: Mapped[str] = mapped_column(String(64), nullable=False)
    record_type: Mapped[str] = mapped_column(String(32), nullable=False)  # lotto_result | color_game_result | color_game_history
    operation: Mapped[str] = mapped_column(String(16), nullable=False, default="upsert")
    destination: Mapped[str] = mapped_column(String(32), nullable=False, default="google_sheets")
    payload: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")  # pending|processing|completed|failed|dead_letter
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    next_attempt_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


# --------------------------------------------------------------------------
# StorageSettings — replaces google_sheets/db.py's `user_storage_settings`.
# --------------------------------------------------------------------------

class StorageSettings(Base):
    __tablename__ = "storage_settings"

    settings_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.user_id"), nullable=False, unique=True)
    storage_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="hybrid")  # local_excel|google_sheets|hybrid
    spreadsheet_mode: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    single_spreadsheet_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lotto_spreadsheet_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    color_games_spreadsheet_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    legacy_spreadsheet_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    sync_direction: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    automatic_sync: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    offline_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_sync_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
