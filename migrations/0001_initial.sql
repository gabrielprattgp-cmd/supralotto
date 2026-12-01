-- SupraLotto initial D1 schema generated from backend/db/models.py.

CREATE TABLE users (
	id INTEGER NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	public_user_id VARCHAR(16), 
	username VARCHAR(64), 
	email VARCHAR(255), 
	status VARCHAR(32) NOT NULL, 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	updated_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	last_seen_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (public_user_id)
);

CREATE TABLE color_game_results (
	id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64), 
	platform VARCHAR(64) NOT NULL, 
	game_name VARCHAR(64) NOT NULL, 
	round_id VARCHAR(64), 
	result_category VARCHAR(32) NOT NULL, 
	result_date VARCHAR(16), 
	result_time VARCHAR(16), 
	winning_color VARCHAR(32), 
	winning_number VARCHAR(16), 
	big_or_small VARCHAR(16), 
	odd_or_even VARCHAR(16), 
	dice_1 VARCHAR(32), 
	dice_2 VARCHAR(32), 
	dice_3 VARCHAR(32), 
	result_combination VARCHAR(255), 
	source VARCHAR(64), 
	status VARCHAR(16) NOT NULL, 
	notes TEXT, 
	ai_pick_1 VARCHAR(32), 
	ai_pick_2 VARCHAR(32), 
	ai_pick_3 VARCHAR(32), 
	match_count INTEGER, 
	result_status VARCHAR(16), 
	streak_color VARCHAR(32), 
	strategy VARCHAR(64), 
	confidence VARCHAR(16), 
	date_saved VARCHAR(32), 
	last_updated VARCHAR(32), 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_color_game_round UNIQUE (platform, game_name, round_id), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE google_connections (
	connection_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	google_account_id VARCHAR(64), 
	google_email VARCHAR(255), 
	google_display_name VARCHAR(255), 
	google_profile_picture VARCHAR(512), 
	encrypted_access_token TEXT, 
	encrypted_refresh_token TEXT, 
	token_expiry VARCHAR(32), 
	granted_scopes VARCHAR(512), 
	connection_status VARCHAR(32) NOT NULL, 
	connected_at VARCHAR(32), 
	last_refreshed_at VARCHAR(32), 
	last_error TEXT, 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	updated_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (connection_id), 
	UNIQUE (user_id), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE google_spreadsheets (
	record_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	spreadsheet_type VARCHAR(32) NOT NULL, 
	spreadsheet_id VARCHAR(128) NOT NULL, 
	spreadsheet_name VARCHAR(255), 
	spreadsheet_url VARCHAR(512), 
	owner_email VARCHAR(255), 
	connection_status VARCHAR(32) NOT NULL, 
	created_by_app BOOLEAN NOT NULL, 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	last_validated_at VARCHAR(32), 
	last_synced_at VARCHAR(32), 
	PRIMARY KEY (record_id), 
	CONSTRAINT uq_user_spreadsheet_type UNIQUE (user_id, spreadsheet_type), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE intelligent_pick_history (
	id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64), 
	platform VARCHAR(64), 
	game_name VARCHAR(64), 
	picks VARCHAR(255), 
	source VARCHAR(16), 
	strategy VARCHAR(64), 
	confidence VARCHAR(16), 
	generated_at VARCHAR(32), 
	evaluated_against_record_id VARCHAR(64), 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE lotto_results (
	id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64), 
	game_name VARCHAR(64) NOT NULL, 
	draw_date VARCHAR(16), 
	draw_time VARCHAR(16), 
	winning_combination VARCHAR(255), 
	jackpot_prize VARCHAR(64), 
	number_of_winners VARCHAR(32), 
	source VARCHAR(64), 
	status VARCHAR(16) NOT NULL, 
	notes TEXT, 
	checksum VARCHAR(64), 
	date_saved VARCHAR(32), 
	last_updated VARCHAR(32), 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_lotto_draw UNIQUE (game_name, draw_date, draw_time), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE memory_container (
	id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64), 
	game_category VARCHAR(32), 
	source_record_id VARCHAR(64), 
	payload JSON, 
	data_quality_score INTEGER, 
	imported_at VARCHAR(32), 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE pattern_statistics (
	id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64), 
	game_category VARCHAR(64), 
	platform VARCHAR(64), 
	game_name VARCHAR(64), 
	pattern_type VARCHAR(64), 
	pattern_value VARCHAR(64), 
	sample_size INTEGER, 
	occurrence_count INTEGER, 
	rolling_window INTEGER, 
	calculated_score NUMERIC, 
	first_observed VARCHAR(32), 
	last_observed VARCHAR(32), 
	last_updated VARCHAR(32), 
	model_version VARCHAR(32), 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_pattern_stat UNIQUE (user_id, game_category, platform, game_name, pattern_type, pattern_value), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE prediction_history (
	id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64), 
	prediction_type VARCHAR(64), 
	platform VARCHAR(64), 
	game_name VARCHAR(64), 
	target_draw_or_round VARCHAR(64), 
	prediction_date VARCHAR(16), 
	prediction_time VARCHAR(16), 
	predicted_values VARCHAR(255), 
	actual_values VARCHAR(255), 
	strategy_id VARCHAR(64), 
	strategy_version VARCHAR(32), 
	original_confidence_score VARCHAR(16), 
	match_count INTEGER, 
	evaluation_result VARCHAR(32), 
	model_version VARCHAR(32), 
	date_evaluated VARCHAR(32), 
	notes TEXT, 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE storage_settings (
	settings_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	storage_mode VARCHAR(16) NOT NULL, 
	spreadsheet_mode VARCHAR(32), 
	single_spreadsheet_id VARCHAR(128), 
	lotto_spreadsheet_id VARCHAR(128), 
	color_games_spreadsheet_id VARCHAR(128), 
	legacy_spreadsheet_id VARCHAR(128), 
	sync_direction VARCHAR(16), 
	automatic_sync BOOLEAN NOT NULL, 
	offline_fallback BOOLEAN NOT NULL, 
	last_sync_at VARCHAR(32), 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	updated_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (settings_id), 
	UNIQUE (user_id), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE TABLE sync_queue (
	queue_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	record_id VARCHAR(64) NOT NULL, 
	record_type VARCHAR(32) NOT NULL, 
	operation VARCHAR(16) NOT NULL, 
	destination VARCHAR(32) NOT NULL, 
	payload JSON, 
	status VARCHAR(16) NOT NULL, 
	attempts INTEGER NOT NULL, 
	last_error TEXT, 
	next_attempt_at VARCHAR(32), 
	created_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	updated_at DATETIME DEFAULT (CURRENT_TIMESTAMP) NOT NULL, 
	PRIMARY KEY (queue_id), 
	FOREIGN KEY(user_id) REFERENCES users (user_id)
);

CREATE UNIQUE INDEX ix_users_user_id ON users (user_id);

CREATE INDEX ix_color_game_results_user_id ON color_game_results (user_id);

CREATE INDEX ix_color_game_user_date ON color_game_results (user_id, result_date);

CREATE INDEX ix_intelligent_pick_history_user_id ON intelligent_pick_history (user_id);

CREATE INDEX ix_lotto_results_user_id ON lotto_results (user_id);

CREATE INDEX ix_memory_container_user_id ON memory_container (user_id);

CREATE INDEX ix_pattern_statistics_user_id ON pattern_statistics (user_id);

CREATE INDEX ix_prediction_history_user_id ON prediction_history (user_id);

CREATE INDEX ix_sync_queue_user_id ON sync_queue (user_id);
