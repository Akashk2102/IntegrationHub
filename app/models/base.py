"""
app/models/base.py — Shared mixin for all ORM models.

Every model inherits TimestampMixin to get:
  created_at  — set once when the row is inserted (UTC)
  updated_at  — updated automatically on every UPDATE

Using server_default and onupdate means the DB engine clock is always
the authority — even if rows are written by scripts or migrations directly.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Root declarative base.  All models inherit from this."""
    pass


class TimestampMixin:
    """Adds created_at and updated_at to any model."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


def new_uuid() -> str:
    """Return a new UUID4 as a string.  Used as column default."""
    return str(uuid.uuid4())
