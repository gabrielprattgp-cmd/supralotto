"""
backend/db/session.py

Engine + session factory with the required auto-detect rule:

    DATABASE_URL set   -> PostgreSQL (Neon)
    DATABASE_URL unset -> SQLite (local dev), file at backend/db/supralotto_dev.db

Neon connection strings normally look like:
    postgresql://user:password@ep-xxxx.us-east-2.aws.neon.tech/dbname?sslmode=require
SQLAlchemy's psycopg2 dialect wants "postgresql+psycopg2://..." — some
providers (Neon included, and Heroku historically) hand out a bare
"postgres://" scheme, which SQLAlchemy 1.4+ rejects outright. Both are
normalized here so pasting Neon's connection string verbatim into
DATABASE_URL just works.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

_DB_DIR = Path(__file__).resolve().parent
_SQLITE_DEV_PATH = _DB_DIR / "supralotto_dev.db"


def _normalize_database_url(raw: str) -> str:
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://") and "+psycopg2" not in raw and "+asyncpg" not in raw:
        raw = raw.replace("postgresql://", "postgresql+psycopg2://", 1)
    return raw


_raw_database_url = os.environ.get("DATABASE_URL", "").strip()
_use_d1 = os.environ.get("SUPRALOTTO_D1", "").strip() == "1"

if _use_d1:
    DATABASE_URL_EFFECTIVE = "cloudflare-d1://binding/DB"
    DATABASE_BACKEND = "cloudflare_d1"
elif _raw_database_url:
    DATABASE_URL_EFFECTIVE = _normalize_database_url(_raw_database_url)
    DATABASE_BACKEND = "postgresql"
else:
    DATABASE_URL_EFFECTIVE = f"sqlite:///{_SQLITE_DEV_PATH}"
    DATABASE_BACKEND = "sqlite"

_engine_kwargs: dict = {"pool_pre_ping": True, "future": True}
if DATABASE_BACKEND == "postgresql":
    # Neon (and most managed Postgres) drop idle connections — pool_recycle
    # avoids handing out a dead connection after a period of inactivity
    # (very relevant for a low-traffic app whose backend process may sit
    # idle between requests, e.g. on Render's free tier).
    _engine_kwargs.update(pool_recycle=280, pool_size=5, max_overflow=5)
else:
    # SQLite + Flask's threaded dev server: allow cross-thread reuse of the
    # same connection (single-file dev DB, no real concurrency concerns).
    _engine_kwargs.update(connect_args={"check_same_thread": False})

_engine: Engine | None = None
SessionLocal: sessionmaker | None = None


def get_engine() -> Engine:
    global _engine, SessionLocal
    if _engine is None:
        if DATABASE_BACKEND == "cloudflare_d1":
            from flask import request
            from sqlalchemy_cloudflare_d1 import create_engine_from_binding

            d1 = request.environ["workers.env"].DB
            _engine = create_engine_from_binding(d1)
        else:
            _engine = create_engine(DATABASE_URL_EFFECTIVE, **_engine_kwargs)
        SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, future=True)
    return _engine


def get_session() -> Iterator[Session]:
    """Context-manager-style session — use as:
        with get_session() as session: ...
    (SessionLocal() is itself a context manager in SQLAlchemy 1.4+/2.0.)
    """
    get_engine()  # ensure SessionLocal is initialized
    return SessionLocal()
