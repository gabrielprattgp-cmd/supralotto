"""
schema.py

SQLite DDL for the Local AI Memory Container. Every table below is local,
free, and file-based (storage/memory/memory.db) — no cloud or paid
services. Domains are kept in clearly separate tables and are never
cross-joined implicitly (Lotto vs Color Game vs Prediction vs Strategy vs
Legacy vs Learning Logs).
"""

DDL_STATEMENTS: list[str] = [
    # ---- Lotto ----------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS lotto_result_memory (
        memory_id INTEGER PRIMARY KEY AUTOINCREMENT,
        record_id TEXT UNIQUE NOT NULL,
        game_name TEXT NOT NULL,
        draw_date TEXT NOT NULL,
        draw_time TEXT,
        number_1 INTEGER, number_2 INTEGER, number_3 INTEGER,
        number_4 INTEGER, number_5 INTEGER, number_6 INTEGER,
        winning_combination TEXT NOT NULL,
        jackpot_prize TEXT,
        winner_count TEXT,
        source TEXT,
        imported_at TEXT NOT NULL,
        processed_at TEXT,
        data_quality_score INTEGER DEFAULT 100,
        is_active INTEGER DEFAULT 1
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_lotto_result_game ON lotto_result_memory(game_name);",
    "CREATE INDEX IF NOT EXISTS idx_lotto_result_date ON lotto_result_memory(draw_date);",

    """
    CREATE TABLE IF NOT EXISTS lotto_number_statistics (
        stat_id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_name TEXT NOT NULL,
        number_value INTEGER NOT NULL,
        total_appearances INTEGER DEFAULT 0,
        appearance_rate REAL DEFAULT 0,
        last_appearance_date TEXT,
        draws_since_last_seen INTEGER DEFAULT 0,
        average_gap REAL DEFAULT 0,
        minimum_gap INTEGER DEFAULT 0,
        maximum_gap INTEGER DEFAULT 0,
        recent_10_frequency INTEGER DEFAULT 0,
        recent_30_frequency INTEGER DEFAULT 0,
        recent_50_frequency INTEGER DEFAULT 0,
        recent_100_frequency INTEGER DEFAULT 0,
        hot_score REAL DEFAULT 0,
        cold_score REAL DEFAULT 0,
        trend_score REAL DEFAULT 0,
        updated_at TEXT,
        UNIQUE(game_name, number_value)
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_lotto_num_stat_game ON lotto_number_statistics(game_name);",

    """
    CREATE TABLE IF NOT EXISTS lotto_combination_statistics (
        combination_stat_id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_name TEXT NOT NULL,
        combination_type TEXT NOT NULL,
        combination_value TEXT NOT NULL,
        occurrence_count INTEGER DEFAULT 0,
        recent_occurrence_count INTEGER DEFAULT 0,
        average_gap REAL DEFAULT 0,
        last_seen_date TEXT,
        trend_score REAL DEFAULT 0,
        updated_at TEXT,
        UNIQUE(game_name, combination_type, combination_value)
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_lotto_combo_game_type ON lotto_combination_statistics(game_name, combination_type);",

    # ---- Color Games ------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS color_game_result_memory (
        memory_id INTEGER PRIMARY KEY AUTOINCREMENT,
        record_id TEXT UNIQUE NOT NULL,
        platform TEXT NOT NULL,
        game_name TEXT NOT NULL,
        round_id TEXT NOT NULL,
        result_date TEXT,
        result_time TEXT,
        winning_color TEXT,
        winning_number TEXT,
        big_small_result TEXT,
        odd_even_result TEXT,
        source TEXT,
        imported_at TEXT NOT NULL,
        processed_at TEXT,
        data_quality_score INTEGER DEFAULT 100,
        is_active INTEGER DEFAULT 1
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_color_result_platform_game ON color_game_result_memory(platform, game_name);",

    """
    CREATE TABLE IF NOT EXISTS color_game_sequence_statistics (
        sequence_stat_id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL,
        game_name TEXT NOT NULL,
        pattern_type TEXT NOT NULL,
        sequence_value TEXT NOT NULL,
        sequence_length INTEGER DEFAULT 1,
        occurrence_count INTEGER DEFAULT 0,
        successor_result TEXT,
        successor_count INTEGER DEFAULT 0,
        estimated_probability REAL DEFAULT 0,
        last_seen_at TEXT,
        updated_at TEXT,
        UNIQUE(platform, game_name, pattern_type, sequence_value, successor_result)
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_color_seq_platform_game ON color_game_sequence_statistics(platform, game_name);",

    # ---- Predictions & Strategy ------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS prediction_memory (
        prediction_id TEXT PRIMARY KEY,
        prediction_type TEXT NOT NULL,      -- 'lotto' | 'color_game'
        platform TEXT,
        game_name TEXT NOT NULL,
        target_draw_or_round TEXT,
        generated_at TEXT NOT NULL,
        predicted_values TEXT NOT NULL,     -- JSON
        actual_values TEXT,                 -- JSON, filled at evaluation time
        strategy_id TEXT NOT NULL,
        strategy_version TEXT NOT NULL,
        confidence_score REAL NOT NULL,
        result_status TEXT DEFAULT 'Pending',  -- Correct/Incorrect/Partial Match/Cancelled/Unable to Evaluate/Pending
        match_count INTEGER,
        evaluation_score REAL,
        notes TEXT
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_pred_type_game ON prediction_memory(prediction_type, game_name);",
    "CREATE INDEX IF NOT EXISTS idx_pred_status ON prediction_memory(result_status);",

    """
    CREATE TABLE IF NOT EXISTS strategy_performance (
        strategy_id TEXT PRIMARY KEY,
        strategy_name TEXT NOT NULL,
        game_category TEXT NOT NULL,        -- 'lotto' | 'color_game'
        game_name TEXT,
        platform TEXT,
        strategy_version TEXT NOT NULL,
        total_predictions INTEGER DEFAULT 0,
        correct_predictions INTEGER DEFAULT 0,
        incorrect_predictions INTEGER DEFAULT 0,
        partial_matches INTEGER DEFAULT 0,
        pending_predictions INTEGER DEFAULT 0,
        accuracy_rate REAL DEFAULT 0,
        rolling_10_accuracy REAL DEFAULT 0,
        rolling_30_accuracy REAL DEFAULT 0,
        rolling_100_accuracy REAL DEFAULT 0,
        average_match_count REAL DEFAULT 0,
        profit_loss_tracking_enabled INTEGER DEFAULT 0,
        performance_score REAL DEFAULT 0,
        reliability_level TEXT DEFAULT 'Unproven',
        last_used_at TEXT,
        last_evaluated_at TEXT,
        status TEXT DEFAULT 'Active'
    );
    """,

    """
    CREATE TABLE IF NOT EXISTS learning_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL,
        game_category TEXT,
        game_name TEXT,
        platform TEXT,
        related_record_id TEXT,
        related_prediction_id TEXT,
        event_summary TEXT,
        previous_value TEXT,
        new_value TEXT,
        created_at TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_learning_events_type ON learning_events(event_type);",

    """
    CREATE TABLE IF NOT EXISTS model_versions (
        model_version_id INTEGER PRIMARY KEY AUTOINCREMENT,
        engine_name TEXT NOT NULL,
        version TEXT NOT NULL,
        configuration_json TEXT,
        training_data_start TEXT,
        training_data_end TEXT,
        records_analyzed INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        status TEXT DEFAULT 'Active',
        notes TEXT
    );
    """,

    # ---- Sync bookkeeping (checksums so we never reprocess a record) -----
    """
    CREATE TABLE IF NOT EXISTS sync_checkpoints (
        source_file TEXT PRIMARY KEY,
        last_row_checksum TEXT,
        last_synced_at TEXT,
        records_seen INTEGER DEFAULT 0
    );
    """,
]


def apply_schema(conn) -> None:
    cur = conn.cursor()
    for stmt in DDL_STATEMENTS:
        cur.execute(stmt)
    conn.commit()
