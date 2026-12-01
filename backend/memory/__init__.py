"""
SupraLotto Local AI Memory Container and Pattern Intelligence.

Architecture:
    Excel Files -> Result Synchronizer -> SQLite Memory Container ->
    Pattern Analyzer -> Strategy Scoring Engine -> Intelligent Pick
    Generator -> Prediction Evaluation -> Updated Memory & Performance Scores

Entirely local and free: SQLite (storage/memory/memory.db) + plain JSON
snapshot files. No paid vector database, paid AI API, Firebase, Supabase,
or cloud-hosted memory service.

DISCLAIMER: Intelligent Picks are generated from historical frequency,
statistical trends, and past prediction performance. Random games cannot
be predicted with certainty, and no result or winning outcome is guaranteed.
"""

from .database import initialize_memory_container, validate_memory_integrity
from .synchronizer import (
    sync_excel_results_to_memory,
    process_new_lotto_results,
    process_new_color_game_results,
)
from .lotto_analyzer import rebuild_lotto_statistics, analyze_lotto_patterns
from .color_game_analyzer import rebuild_color_game_statistics, analyze_color_game_patterns
from .intelligent_pick_engine import generate_lotto_intelligent_pick, generate_color_game_intelligent_pick, DISCLAIMER
from .prediction_evaluator import evaluate_pending_predictions, cancel_prediction
from .performance_tracker import update_strategy_performance
from .backup_manager import create_memory_backup, create_memory_snapshot, list_memory_backups, restore_memory_backup
from .memory_rebuilder import rebuild_memory
from .model_registry import register_model_version, get_active_model_version, list_model_versions

__all__ = [
    "initialize_memory_container", "validate_memory_integrity",
    "sync_excel_results_to_memory", "process_new_lotto_results", "process_new_color_game_results",
    "rebuild_lotto_statistics", "analyze_lotto_patterns",
    "rebuild_color_game_statistics", "analyze_color_game_patterns",
    "generate_lotto_intelligent_pick", "generate_color_game_intelligent_pick", "DISCLAIMER",
    "evaluate_pending_predictions", "cancel_prediction",
    "update_strategy_performance",
    "create_memory_backup", "create_memory_snapshot", "list_memory_backups", "restore_memory_backup",
    "rebuild_memory",
    "register_model_version", "get_active_model_version", "list_model_versions",
]
