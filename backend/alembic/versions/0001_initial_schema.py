"""initial schema — all 11 SupraLotto tables

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-07-15

Hand-authored to match backend/db/models.py exactly (no live DB was
available to run `alembic revision --autogenerate` against in this
environment — verify with `alembic check` against a real Neon/SQLite
target before relying on autogenerate for future revisions).
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(64), nullable=False, unique=True),
        sa.Column("public_user_id", sa.String(16), unique=True, nullable=True),
        sa.Column("username", sa.String(64), nullable=True),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_users_user_id", "users", ["user_id"])

    op.create_table(
        "color_game_results",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=True),
        sa.Column("platform", sa.String(64), nullable=False),
        sa.Column("game_name", sa.String(64), nullable=False),
        sa.Column("round_id", sa.String(64), nullable=True),
        sa.Column("result_category", sa.String(32), nullable=False, server_default="Color Game Results"),
        sa.Column("result_date", sa.String(16), nullable=True),
        sa.Column("result_time", sa.String(16), nullable=True),
        sa.Column("winning_color", sa.String(32), nullable=True),
        sa.Column("winning_number", sa.String(16), nullable=True),
        sa.Column("big_or_small", sa.String(16), nullable=True),
        sa.Column("odd_or_even", sa.String(16), nullable=True),
        sa.Column("dice_1", sa.String(32), nullable=True),
        sa.Column("dice_2", sa.String(32), nullable=True),
        sa.Column("dice_3", sa.String(32), nullable=True),
        sa.Column("result_combination", sa.String(255), nullable=True),
        sa.Column("source", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="Active"),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("ai_pick_1", sa.String(32), nullable=True),
        sa.Column("ai_pick_2", sa.String(32), nullable=True),
        sa.Column("ai_pick_3", sa.String(32), nullable=True),
        sa.Column("match_count", sa.Integer, nullable=True),
        sa.Column("result_status", sa.String(16), nullable=True),
        sa.Column("streak_color", sa.String(32), nullable=True),
        sa.Column("strategy", sa.String(64), nullable=True),
        sa.Column("confidence", sa.String(16), nullable=True),
        sa.Column("date_saved", sa.String(32), nullable=True),
        sa.Column("last_updated", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("platform", "game_name", "round_id", name="uq_color_game_round"),
    )
    op.create_index("ix_color_game_user_date", "color_game_results", ["user_id", "result_date"])
    op.create_index("ix_color_game_results_user_id", "color_game_results", ["user_id"])

    op.create_table(
        "lotto_results",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=True),
        sa.Column("game_name", sa.String(64), nullable=False),
        sa.Column("draw_date", sa.String(16), nullable=True),
        sa.Column("draw_time", sa.String(16), nullable=True),
        sa.Column("winning_combination", sa.String(255), nullable=True),
        sa.Column("jackpot_prize", sa.String(64), nullable=True),
        sa.Column("number_of_winners", sa.String(32), nullable=True),
        sa.Column("source", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="Active"),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("checksum", sa.String(64), nullable=True),
        sa.Column("date_saved", sa.String(32), nullable=True),
        sa.Column("last_updated", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("game_name", "draw_date", "draw_time", name="uq_lotto_draw"),
    )
    op.create_index("ix_lotto_results_user_id", "lotto_results", ["user_id"])

    op.create_table(
        "prediction_history",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=True),
        sa.Column("prediction_type", sa.String(64), nullable=True),
        sa.Column("platform", sa.String(64), nullable=True),
        sa.Column("game_name", sa.String(64), nullable=True),
        sa.Column("target_draw_or_round", sa.String(64), nullable=True),
        sa.Column("prediction_date", sa.String(16), nullable=True),
        sa.Column("prediction_time", sa.String(16), nullable=True),
        sa.Column("predicted_values", sa.String(255), nullable=True),
        sa.Column("actual_values", sa.String(255), nullable=True),
        sa.Column("strategy_id", sa.String(64), nullable=True),
        sa.Column("strategy_version", sa.String(32), nullable=True),
        sa.Column("original_confidence_score", sa.String(16), nullable=True),
        sa.Column("match_count", sa.Integer, nullable=True),
        sa.Column("evaluation_result", sa.String(32), nullable=True),
        sa.Column("model_version", sa.String(32), nullable=True),
        sa.Column("date_evaluated", sa.String(32), nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_prediction_history_user_id", "prediction_history", ["user_id"])

    op.create_table(
        "intelligent_pick_history",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=True),
        sa.Column("platform", sa.String(64), nullable=True),
        sa.Column("game_name", sa.String(64), nullable=True),
        sa.Column("picks", sa.String(255), nullable=True),
        sa.Column("source", sa.String(16), nullable=True),
        sa.Column("strategy", sa.String(64), nullable=True),
        sa.Column("confidence", sa.String(16), nullable=True),
        sa.Column("generated_at", sa.String(32), nullable=True),
        sa.Column("evaluated_against_record_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_intelligent_pick_history_user_id", "intelligent_pick_history", ["user_id"])

    op.create_table(
        "pattern_statistics",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=True),
        sa.Column("game_category", sa.String(64), nullable=True),
        sa.Column("platform", sa.String(64), nullable=True),
        sa.Column("game_name", sa.String(64), nullable=True),
        sa.Column("pattern_type", sa.String(64), nullable=True),
        sa.Column("pattern_value", sa.String(64), nullable=True),
        sa.Column("sample_size", sa.Integer, nullable=True),
        sa.Column("occurrence_count", sa.Integer, nullable=True),
        sa.Column("rolling_window", sa.Integer, nullable=True),
        sa.Column("calculated_score", sa.Numeric, nullable=True),
        sa.Column("first_observed", sa.String(32), nullable=True),
        sa.Column("last_observed", sa.String(32), nullable=True),
        sa.Column("last_updated", sa.String(32), nullable=True),
        sa.Column("model_version", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "game_category", "platform", "game_name", "pattern_type", "pattern_value",
                             name="uq_pattern_stat"),
    )

    op.create_table(
        "memory_container",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=True),
        sa.Column("game_category", sa.String(32), nullable=True),
        sa.Column("source_record_id", sa.String(64), nullable=True),
        sa.Column("payload", sa.JSON, nullable=True),
        sa.Column("data_quality_score", sa.Integer, nullable=True),
        sa.Column("imported_at", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_memory_container_user_id", "memory_container", ["user_id"])

    op.create_table(
        "google_connections",
        sa.Column("connection_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=False, unique=True),
        sa.Column("google_account_id", sa.String(64), nullable=True),
        sa.Column("google_email", sa.String(255), nullable=True),
        sa.Column("google_display_name", sa.String(255), nullable=True),
        sa.Column("google_profile_picture", sa.String(512), nullable=True),
        sa.Column("encrypted_access_token", sa.Text, nullable=True),
        sa.Column("encrypted_refresh_token", sa.Text, nullable=True),
        sa.Column("token_expiry", sa.String(32), nullable=True),
        sa.Column("granted_scopes", sa.String(512), nullable=True),
        sa.Column("connection_status", sa.String(32), nullable=False, server_default="not_connected"),
        sa.Column("connected_at", sa.String(32), nullable=True),
        sa.Column("last_refreshed_at", sa.String(32), nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        "google_spreadsheets",
        sa.Column("record_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("spreadsheet_type", sa.String(32), nullable=False, server_default="single"),
        sa.Column("spreadsheet_id", sa.String(128), nullable=False),
        sa.Column("spreadsheet_name", sa.String(255), nullable=True),
        sa.Column("spreadsheet_url", sa.String(512), nullable=True),
        sa.Column("owner_email", sa.String(255), nullable=True),
        sa.Column("connection_status", sa.String(32), nullable=False, server_default="connected"),
        sa.Column("created_by_app", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("last_validated_at", sa.String(32), nullable=True),
        sa.Column("last_synced_at", sa.String(32), nullable=True),
        sa.UniqueConstraint("user_id", "spreadsheet_type", name="uq_user_spreadsheet_type"),
    )

    op.create_table(
        "sync_queue",
        sa.Column("queue_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("record_id", sa.String(64), nullable=False),
        sa.Column("record_type", sa.String(32), nullable=False),
        sa.Column("operation", sa.String(16), nullable=False, server_default="upsert"),
        sa.Column("destination", sa.String(32), nullable=False, server_default="google_sheets"),
        sa.Column("payload", sa.JSON, nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("next_attempt_at", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_sync_queue_user_id", "sync_queue", ["user_id"])

    op.create_table(
        "storage_settings",
        sa.Column("settings_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.user_id"), nullable=False, unique=True),
        sa.Column("storage_mode", sa.String(16), nullable=False, server_default="hybrid"),
        sa.Column("spreadsheet_mode", sa.String(32), nullable=True),
        sa.Column("single_spreadsheet_id", sa.String(128), nullable=True),
        sa.Column("lotto_spreadsheet_id", sa.String(128), nullable=True),
        sa.Column("color_games_spreadsheet_id", sa.String(128), nullable=True),
        sa.Column("legacy_spreadsheet_id", sa.String(128), nullable=True),
        sa.Column("sync_direction", sa.String(16), nullable=True),
        sa.Column("automatic_sync", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("offline_fallback", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("last_sync_at", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("storage_settings")
    op.drop_table("sync_queue")
    op.drop_table("google_spreadsheets")
    op.drop_table("google_connections")
    op.drop_table("memory_container")
    op.drop_table("pattern_statistics")
    op.drop_table("intelligent_pick_history")
    op.drop_table("prediction_history")
    op.drop_table("lotto_results")
    op.drop_table("color_game_results")
    op.drop_table("users")
