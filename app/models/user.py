"""
app/models/user.py — User account model.

Design notes
────────────
• password_hash — bcrypt hash; plaintext is NEVER stored
• is_active      — soft-disable accounts without deleting data
• is_verified    — email verification gate (optional in early stages)
• One User → Many Integrations (cascade delete removes all integrations
  when a user account is deleted)

Relationships defined here use string forward references ("Integration")
to avoid circular imports — SQLAlchemy resolves them lazily.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, new_uuid

if TYPE_CHECKING:
    from app.models.integration import Integration


class User(Base, TimestampMixin):
    __tablename__ = "users"

    # ── Primary key ───────────────────────────────────────────────────────────
    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_uuid
    )

    # ── Identity ──────────────────────────────────────────────────────────────
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # ── Auth ──────────────────────────────────────────────────────────────────
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)

    # ── Status ────────────────────────────────────────────────────────────────
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # ── Relationships ─────────────────────────────────────────────────────────
    integrations: Mapped[list[Integration]] = relationship(
        "Integration",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    # ── Indexes ───────────────────────────────────────────────────────────────
    __table_args__ = (
        Index("ix_users_email", "email"),
    )

    def __repr__(self) -> str:
        return f"<User id={self.id!r} email={self.email!r}>"
