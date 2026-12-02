"""
backend/db/repositories.py

Thin CRUD-per-model data access layer. Repositories know SQLAlchemy;
they do NOT know business rules (duplicate detection, win/loss evaluation,
Excel export, Google Sheets sync) — that's services.py. This split mirrors
the existing storage/*_excel_storage.py (data access) vs
services/result_pipeline.py (orchestration) separation already in the
codebase, so the pattern should feel familiar when extending it to the
remaining models (Lotto, Predictions, etc. — see MIGRATION_NOTES.md).
"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select, delete as sa_delete
from sqlalchemy.orm import Session

from . import models as m


class ColorGameResultRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_by_id(self, record_id: str) -> Optional[m.ColorGameResult]:
        return self.session.get(m.ColorGameResult, record_id)

    def exists_by_round(self, platform: str, game_name: str, round_id: str) -> bool:
        stmt = select(m.ColorGameResult).where(
            m.ColorGameResult.platform == platform,
            m.ColorGameResult.game_name == game_name,
            m.ColorGameResult.round_id == round_id,
            m.ColorGameResult.status != "Deleted",
        )
        return self.session.execute(stmt).first() is not None

    def exists_by_composite(self, platform: str, game_name: str, result_date: str,
                             result_time: str, dice: tuple[str, str, str]) -> bool:
        stmt = select(m.ColorGameResult).where(
            m.ColorGameResult.platform == platform,
            m.ColorGameResult.game_name == game_name,
            m.ColorGameResult.result_date == result_date,
            m.ColorGameResult.result_time == result_time,
            m.ColorGameResult.dice_1 == dice[0],
            m.ColorGameResult.dice_2 == dice[1],
            m.ColorGameResult.dice_3 == dice[2],
            m.ColorGameResult.status != "Deleted",
        )
        return self.session.execute(stmt).first() is not None

    def add(self, record: m.ColorGameResult) -> m.ColorGameResult:
        self.session.add(record)
        self.session.flush()  # assigns defaults / raises constraint errors before commit
        return record

    def list(self, *, user_id: Optional[str] = None, platform: Optional[str] = None,
              game_name: Optional[str] = None, result_category: Optional[str] = None,
              start_date: Optional[str] = None, end_date: Optional[str] = None,
              include_deleted: bool = False, limit: Optional[int] = None) -> list[m.ColorGameResult]:
        stmt = select(m.ColorGameResult)
        if not include_deleted:
            stmt = stmt.where(m.ColorGameResult.status != "Deleted")
        if platform:
            stmt = stmt.where(m.ColorGameResult.platform.ilike(platform))
        if game_name:
            stmt = stmt.where(m.ColorGameResult.game_name.ilike(game_name))
        if result_category:
            stmt = stmt.where(m.ColorGameResult.result_category == result_category)
        if start_date:
            stmt = stmt.where(m.ColorGameResult.result_date >= start_date)
        if end_date:
            stmt = stmt.where(m.ColorGameResult.result_date <= end_date)
        if user_id:
            # Same "legacy unscoped rows stay visible" rule as the Excel
            # backend (backend/storage/color_games_excel_storage.py) — a
            # NULL/empty user_id row is treated as unscoped, not orphaned.
            stmt = stmt.where(
                (m.ColorGameResult.user_id == user_id) | (m.ColorGameResult.user_id.is_(None)) | (m.ColorGameResult.user_id == "")
            )
        # Deterministic newest-first order. Ordering by date alone left every
        # round from the same day tied, so different consumers could disagree
        # about which color was the current streak.
        stmt = stmt.order_by(
            m.ColorGameResult.result_date.desc(),
            m.ColorGameResult.result_time.desc(),
            m.ColorGameResult.created_at.desc(),
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(self.session.execute(stmt).scalars().all())

    def update(self, record_id: str, updates: dict[str, Any]) -> bool:
        record = self.get_by_id(record_id)
        if not record:
            return False
        for key, value in updates.items():
            if hasattr(record, key):
                setattr(record, key, value)
        self.session.flush()
        return True

    def soft_delete(self, record_id: str, last_updated: str) -> bool:
        return self.update(record_id, {"status": "Deleted", "last_updated": last_updated})

    def clear_all(self, user_id: Optional[str], last_updated: str) -> int:
        rows = self.list(user_id=user_id, include_deleted=False)
        for row in rows:
            row.status = "Deleted"
            row.last_updated = last_updated
        self.session.flush()
        return len(rows)


class UserRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_by_session_id(self, user_id: str) -> Optional[m.User]:
        stmt = select(m.User).where(m.User.user_id == user_id)
        return self.session.execute(stmt).scalar_one_or_none()

    def create(self, user: m.User) -> m.User:
        self.session.add(user)
        self.session.flush()
        return user

    def update_username(self, user_id: str, new_username: str) -> Optional[m.User]:
        user = self.get_by_session_id(user_id)
        if not user:
            return None
        user.username = new_username
        self.session.flush()
        return user


class LottoResultRepository:
    """Built for Phase 1 of the Google Sheets -> PostgreSQL migration audit
    (backend/db/migration_audit.py) — Lotto Results has a real unique
    constraint (game_name, draw_date, draw_time), so exists_by_draw() mirrors
    that exactly rather than inventing a separate notion of "duplicate"."""

    def __init__(self, session: Session):
        self.session = session

    def get_by_id(self, record_id: str) -> Optional[m.LottoResult]:
        return self.session.get(m.LottoResult, record_id)

    def exists_by_draw(self, game_name: str, draw_date: str, draw_time: str) -> bool:
        stmt = select(m.LottoResult).where(
            m.LottoResult.game_name == game_name,
            m.LottoResult.draw_date == draw_date,
            m.LottoResult.draw_time == draw_time,
            m.LottoResult.status != "Deleted",
        )
        return self.session.execute(stmt).first() is not None

    def add(self, record: m.LottoResult) -> m.LottoResult:
        self.session.add(record)
        self.session.flush()
        return record

    def list(self, *, user_id: Optional[str] = None, game_name: Optional[str] = None,
              start_date: Optional[str] = None, end_date: Optional[str] = None,
              include_deleted: bool = False) -> list[m.LottoResult]:
        stmt = select(m.LottoResult)
        if not include_deleted:
            stmt = stmt.where(m.LottoResult.status != "Deleted")
        if game_name:
            stmt = stmt.where(m.LottoResult.game_name.ilike(game_name))
        if start_date:
            stmt = stmt.where(m.LottoResult.draw_date >= start_date)
        if end_date:
            stmt = stmt.where(m.LottoResult.draw_date <= end_date)
        if user_id:
            # Same "legacy unscoped rows stay visible" rule as ColorGameResult.
            stmt = stmt.where(
                (m.LottoResult.user_id == user_id) | (m.LottoResult.user_id.is_(None)) | (m.LottoResult.user_id == "")
            )
        stmt = stmt.order_by(m.LottoResult.draw_date.desc())
        return list(self.session.execute(stmt).scalars().all())

    def update(self, record_id: str, updates: dict[str, Any]) -> bool:
        record = self.get_by_id(record_id)
        if not record:
            return False
        for key, value in updates.items():
            if hasattr(record, key):
                setattr(record, key, value)
        self.session.flush()
        return True

    def soft_delete(self, record_id: str, last_updated: str) -> bool:
        return self.update(record_id, {"status": "Deleted", "last_updated": last_updated})


class PredictionHistoryRepository:
    """PredictionHistory has NO database-level unique constraint (see
    MIGRATION_AUDIT_SURVEY.md section 1) — exists_by_key() enforces
    deterministic-key dedupe at the application layer only. This is a real,
    documented limitation carried into Phase 2 planning (a future Alembic
    migration adding a unique constraint would make this safer), not
    something this repository can silently fix."""

    def __init__(self, session: Session):
        self.session = session

    def get_by_id(self, record_id: str) -> Optional[m.PredictionHistory]:
        return self.session.get(m.PredictionHistory, record_id)

    def exists_by_key(self, user_id: Optional[str], prediction_type: Optional[str], platform: Optional[str],
                       game_name: Optional[str], target_draw_or_round: Optional[str], prediction_date: Optional[str]) -> bool:
        stmt = select(m.PredictionHistory).where(
            m.PredictionHistory.prediction_type == prediction_type,
            m.PredictionHistory.platform == platform,
            m.PredictionHistory.game_name == game_name,
            m.PredictionHistory.target_draw_or_round == target_draw_or_round,
            m.PredictionHistory.prediction_date == prediction_date,
        )
        if user_id:
            stmt = stmt.where(
                (m.PredictionHistory.user_id == user_id) | (m.PredictionHistory.user_id.is_(None))
            )
        return self.session.execute(stmt).first() is not None

    def add(self, record: m.PredictionHistory) -> m.PredictionHistory:
        self.session.add(record)
        self.session.flush()
        return record

    def list(self, *, user_id: Optional[str] = None) -> list[m.PredictionHistory]:
        stmt = select(m.PredictionHistory)
        if user_id:
            stmt = stmt.where(
                (m.PredictionHistory.user_id == user_id) | (m.PredictionHistory.user_id.is_(None))
            )
        stmt = stmt.order_by(m.PredictionHistory.created_at.desc())
        return list(self.session.execute(stmt).scalars().all())


class IntelligentPickHistoryRepository:
    """Same application-layer-only dedupe caveat as PredictionHistoryRepository
    — IntelligentPickHistory has no DB unique constraint either."""

    def __init__(self, session: Session):
        self.session = session

    def get_by_id(self, record_id: str) -> Optional[m.IntelligentPickHistory]:
        return self.session.get(m.IntelligentPickHistory, record_id)

    def exists_by_key(self, user_id: Optional[str], generated_at: Optional[str],
                       game_name: Optional[str], picks: Optional[str]) -> bool:
        stmt = select(m.IntelligentPickHistory).where(
            m.IntelligentPickHistory.generated_at == generated_at,
            m.IntelligentPickHistory.game_name == game_name,
            m.IntelligentPickHistory.picks == picks,
        )
        if user_id:
            stmt = stmt.where(
                (m.IntelligentPickHistory.user_id == user_id) | (m.IntelligentPickHistory.user_id.is_(None))
            )
        return self.session.execute(stmt).first() is not None

    def add(self, record: m.IntelligentPickHistory) -> m.IntelligentPickHistory:
        self.session.add(record)
        self.session.flush()
        return record

    def list(self, *, user_id: Optional[str] = None) -> list[m.IntelligentPickHistory]:
        stmt = select(m.IntelligentPickHistory)
        if user_id:
            stmt = stmt.where(
                (m.IntelligentPickHistory.user_id == user_id) | (m.IntelligentPickHistory.user_id.is_(None))
            )
        stmt = stmt.order_by(m.IntelligentPickHistory.created_at.desc())
        return list(self.session.execute(stmt).scalars().all())


class PatternStatisticsRepository:
    """PatternStatistics DOES have a real unique constraint
    (uq_pattern_stat: user_id, game_category, platform, game_name,
    pattern_type, pattern_value) — exists_by_key() mirrors it exactly."""

    def __init__(self, session: Session):
        self.session = session

    def get_by_id(self, record_id: str) -> Optional[m.PatternStatistics]:
        return self.session.get(m.PatternStatistics, record_id)

    def exists_by_key(self, user_id: Optional[str], game_category: Optional[str], platform: Optional[str],
                       game_name: Optional[str], pattern_type: Optional[str], pattern_value: Optional[str]) -> bool:
        stmt = select(m.PatternStatistics).where(
            m.PatternStatistics.user_id == user_id,
            m.PatternStatistics.game_category == game_category,
            m.PatternStatistics.platform == platform,
            m.PatternStatistics.game_name == game_name,
            m.PatternStatistics.pattern_type == pattern_type,
            m.PatternStatistics.pattern_value == pattern_value,
        )
        return self.session.execute(stmt).first() is not None

    def add(self, record: m.PatternStatistics) -> m.PatternStatistics:
        self.session.add(record)
        self.session.flush()
        return record

    def list(self, *, user_id: Optional[str] = None) -> list[m.PatternStatistics]:
        stmt = select(m.PatternStatistics)
        if user_id:
            stmt = stmt.where(m.PatternStatistics.user_id == user_id)
        stmt = stmt.order_by(m.PatternStatistics.created_at.desc())
        return list(self.session.execute(stmt).scalars().all())


# NOTE: MemoryContainerRepository, GoogleConnectionRepository,
# GoogleSpreadsheetRepository, SyncQueueRepository, StorageSettingsRepository
# (the latter 4 already have full CRUD in db/google_repository.py under a
# different, dict-based API — a Repository-class wrapper for them is not
# needed for the migration audit tool) follow the exact same shape as
# ColorGameResultRepository above if ever needed. Left as a follow-up per
# MIGRATION_NOTES.md. As of Phase 1 of the Google Sheets migration audit
# (see backend/db/migration_audit.py), repositories now exist for all 5
# worksheet types supported in that phase: ColorGameResult, LottoResult,
# PredictionHistory, IntelligentPickHistory, PatternStatistics.
