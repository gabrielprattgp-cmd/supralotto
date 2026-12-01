"""
SupraLotto local Excel storage package.

Provides a free, local, file-based persistence layer for Lotto results,
Color Games results, predictions, and legacy migrated data using
openpyxl-backed .xlsx workbooks. No paid database, cloud storage, or
external API is used.

Modules:
    excel_manager            - low-level safe read/write helpers shared by all storage modules
    lotto_excel_storage       - Lotto results CRUD
    color_games_excel_storage - Color Games results + predictions CRUD
    legacy_excel_importer     - import/migrate old Excel/CSV/JSON data
    backup_manager             - workbook backup + restore
"""

from .excel_manager import (
    STORAGE_DIR,
    LOTTO_FILE,
    COLOR_GAMES_FILE,
    LEGACY_FILE,
    initialize_excel_storage,
    validate_excel_files,
)
from . import lotto_excel_storage as lotto
from . import color_games_excel_storage as color_games
from . import legacy_excel_importer as legacy
from . import backup_manager as backups

__all__ = [
    "STORAGE_DIR",
    "LOTTO_FILE",
    "COLOR_GAMES_FILE",
    "LEGACY_FILE",
    "initialize_excel_storage",
    "validate_excel_files",
    "lotto",
    "color_games",
    "legacy",
    "backups",
]
