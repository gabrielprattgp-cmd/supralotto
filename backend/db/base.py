"""Declarative base — separate module so both models.py and Alembic's
env.py can import it without a circular import through session.py."""
from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
