"""
backup_manager.py

Backup and restore for the three storage workbooks. Backups are timestamped
copies saved to storage/backups/ and are never overwritten or auto-deleted.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import excel_manager as em

WORKBOOKS = {
    "lotto_results": em.LOTTO_FILE,
    "color_games_results": em.COLOR_GAMES_FILE,
    "legacy_results": em.LEGACY_FILE,
}


def create_excel_backup(target: Optional[Path] = None) -> list[str]:
    """
    Create a timestamped backup copy of one workbook (if `target` given) or
    all three workbooks (if `target` is None). Returns list of backup file
    paths created. Skips files that don't exist yet (nothing to back up).
    """
    em.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    targets = [target] if target else list(WORKBOOKS.values())

    created: list[str] = []
    for path in targets:
        path = Path(path)
        if not path.exists():
            em.logger.warning("Skipping backup, file not found: %s", path)
            continue
        backup_name = f"{path.stem}_backup_{ts}{path.suffix}"
        backup_path = em.BACKUP_DIR / backup_name
        shutil.copy2(path, backup_path)
        created.append(str(backup_path))
        em.logger.info("Backup created: %s", backup_path)
    return created


def list_backups(prefix: Optional[str] = None) -> list[dict[str, Any]]:
    """List available backups, newest first."""
    em.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(em.BACKUP_DIR.glob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for f in files:
        if prefix and not f.name.startswith(prefix):
            continue
        stat = f.stat()
        out.append({
            "filename": f.name,
            "path": str(f),
            "size_bytes": stat.st_size,
            "created": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return out


def restore_backup(backup_filename: str, confirm: bool = False) -> str:
    """
    Restore a backup over its corresponding live workbook. Requires
    confirm=True (the admin panel / API must get explicit user confirmation
    before calling this with confirm=True). The live file being replaced is
    itself backed up first, so a restore can always be undone.
    """
    if not confirm:
        raise em.ExcelStorageError("Restore requires explicit confirmation (confirm=True).")

    backup_path = em.BACKUP_DIR / backup_filename
    if not backup_path.exists():
        raise em.ExcelStorageError(f"Backup not found: {backup_filename}")

    stem = backup_path.stem.split("_backup_")[0]
    live_path = None
    for key, path in WORKBOOKS.items():
        if Path(path).stem == stem:
            live_path = Path(path)
            break
    if live_path is None:
        raise em.ExcelStorageError(f"Could not determine which workbook '{backup_filename}' belongs to.")

    # Safety net: back up the current live file before overwriting it.
    if live_path.exists():
        create_excel_backup(live_path)

    shutil.copy2(backup_path, live_path)
    em.logger.info("Restored %s from backup %s", live_path.name, backup_filename)
    return str(live_path)
