"""
config.py

Loads /config/pattern_engine.json (repo-root-relative). Cached after first
read; call reload_config() if the file is edited while the app is running.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "pattern_engine.json"

_DEFAULTS: dict[str, Any] = {
    "rolling_windows": [10, 20, 30, 50, 100],
    "minimum_records_required": 30,
    "maximum_displayed_confidence": 85,
    "enable_lotto_intelligent_picks": True,
    "enable_color_game_intelligent_picks": True,
    "enable_cross_platform_analysis": False,
    "enable_machine_learning": False,
    "exclude_low_quality_records": True,
    "minimum_data_quality_score": 80,
    "automatic_evaluation": True,
    "create_backup_before_rebuild": True,
}

_cache: dict[str, Any] | None = None


def get_config() -> dict[str, Any]:
    global _cache
    if _cache is None:
        _cache = reload_config()
    return _cache


def reload_config() -> dict[str, Any]:
    global _cache
    cfg = dict(_DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass  # fall back to defaults rather than crash
    _cache = cfg
    return cfg
