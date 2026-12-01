"""
backend/db/ — SQLAlchemy-backed persistence layer (Neon PostgreSQL in
production, SQLite for local dev), replacing openpyxl Excel as SupraLotto's
source of truth.

Auto-detection (per spec):
    DATABASE_URL set   -> PostgreSQL (Neon)
    DATABASE_URL unset -> SQLite file at backend/db/supralotto_dev.db

Everything else in this package (models.py, session.py, repositories.py,
services.py) is backend-agnostic — SQLAlchemy Core/ORM abstracts the SQL
dialect differences, so the same model/repository/service code runs against
either engine without change.

Package layout:
    backend/db/
        __init__.py          <- this file: re-exports the public surface
        session.py            engine + session factory, DATABASE_URL detection
        models.py              SQLAlchemy ORM models (all 11 tables)
        base.py                 declarative Base
        repositories.py        thin CRUD-per-model data access layer
        services.py             business logic (dedupe, stats, evaluation —
                                 mirrors the existing storage/*_excel_storage.py
                                 module contracts so routes can swap in a
                                 drop-in replacement)
        excel_export.py         DB -> Excel one-way export (Excel is now
                                 export-only, never source of truth)
        excel_migration.py      one-time Excel -> DB backfill, idempotent,
                                 run automatically on first boot if DB is empty
    backend/alembic/
        env.py, script.py.mako, versions/0001_initial.py
    backend/alembic.ini
"""

from .session import get_engine, get_session, SessionLocal, DATABASE_BACKEND, DATABASE_URL_EFFECTIVE
from .base import Base

__all__ = [
    "get_engine", "get_session", "SessionLocal", "Base",
    "DATABASE_BACKEND", "DATABASE_URL_EFFECTIVE",
]
