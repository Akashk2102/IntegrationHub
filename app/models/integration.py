"""
app/models/integration.py — Integration and Credential models.

Concept: What is an Integration?
─────────────────────────────────
An Integration is one configured connection between a user and an external
service (e.g. "Alice's GitHub account", "Bob's Stripe live-mode").

A single user can have multiple integrations for the same service (e.g.
two different GitHub organisations).

IntegrationStatus lifecycle:
  PENDING → ACTIVE        (credential verified)
  ACTIVE  → ERROR         (API call failed, auth expired)
  ACTIVE  → DISCONNECTED  (user revoked)

AuthType:
  OAUTH2    — tokens obtained via OAuth 2.0 Authorization Code flow
  API_KEY   — static key provided by the user
  BASIC     — username + password (rare, legacy services)

Credential model:
  Stores auth material encrypted at rest.
  The encrypted_value column holds a Fernet ciphertext — meaningless
  without the CREDENTIAL_ENCRYPTION_KEY env var.

  One Integration has exactly one Credential (1:1 relationship).
"""
from __future__ import annotations

import enum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Enum as SAEnum,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, new_uuid

if TYPE_CHECKING:
    from app.models.user import User
    from app.models.api_request import ApiRequest
    from app.models.webhook_event import WebhookEvent


# ── Enums ─────────────────────────────────────────────────────────────────────

class IntegrationStatus(str, enum.Enum):
    PENDING      = "pending"       # just created, not yet verified
    ACTIVE       = "active"        # working
    ERROR        = "error"         # last request failed
    DISCONNECTED = "disconnected"  # user revoked


class AuthType(str, enum.Enum):
    OAUTH2  = "oauth2"
    API_KEY = "api_key"
    BASIC   = "basic"


# ── Integration ───────────────────────────────────────────────────────────────

class Integration(Base, TimestampMixin):
    """One user ↔ one external service configuration."""

    __tablename__ = "integrations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)

    # ── Ownership ─────────────────────────────────────────────────────────────
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )

    # ── Service identity ──────────────────────────────────────────────────────
    # service_name — slugified name, e.g. "github", "stripe", "slack"
    service_name: Mapped[str] = mapped_column(String(100), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # ── Authentication ────────────────────────────────────────────────────────
    auth_type: Mapped[AuthType] = mapped_column(
        SAEnum(AuthType), nullable=False
    )
    status: Mapped[IntegrationStatus] = mapped_column(
        SAEnum(IntegrationStatus),
        default=IntegrationStatus.PENDING,
        nullable=False,
    )

    # ── Service-specific metadata (JSON stored as text) ───────────────────────
    # e.g. {"base_url": "https://api.github.com", "scope": "repo read:user"}
    config: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── Webhook ───────────────────────────────────────────────────────────────
    webhook_secret: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )  # Fernet-encrypted HMAC secret

    # ── Relationships ─────────────────────────────────────────────────────────
    user: Mapped[User] = relationship("User", back_populates="integrations")

    credential: Mapped[Credential | None] = relationship(
        "Credential",
        back_populates="integration",
        cascade="all, delete-orphan",
        uselist=False,   # 1:1
        lazy="selectin",
    )

    api_requests: Mapped[list[ApiRequest]] = relationship(
        "ApiRequest",
        back_populates="integration",
        cascade="all, delete-orphan",
        lazy="dynamic",
    )

    webhook_events: Mapped[list[WebhookEvent]] = relationship(
        "WebhookEvent",
        back_populates="integration",
        cascade="all, delete-orphan",
        lazy="dynamic",
    )

    # ── Constraints & indexes ─────────────────────────────────────────────────
    __table_args__ = (
        # A user can have multiple integrations per service (e.g. two GitHub orgs)
        # but each must have a unique display name per service
        Index("ix_integrations_user_id", "user_id"),
        Index("ix_integrations_service_name", "service_name"),
        Index("ix_integrations_status", "status"),
    )

    def __repr__(self) -> str:
        return (
            f"<Integration id={self.id!r} service={self.service_name!r} "
            f"status={self.status!r}>"
        )


# ── Credential ────────────────────────────────────────────────────────────────

class Credential(Base, TimestampMixin):
    """
    Stores encrypted authentication material for one Integration.

    encrypted_value holds a JSON dict encrypted with Fernet:
      For OAUTH2:   {"access_token": "...", "refresh_token": "...", "expires_at": "..."}
      For API_KEY:  {"api_key": "..."}
      For BASIC:    {"username": "...", "password": "..."}

    The JSON is serialized then encrypted — the DB only ever sees ciphertext.
    """

    __tablename__ = "credentials"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)

    integration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("integrations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,   # enforces 1:1 with Integration
    )

    # Fernet-encrypted JSON blob
    encrypted_value: Mapped[str] = mapped_column(Text, nullable=False)

    # ── OAuth-specific metadata (not encrypted — not secret) ──────────────────
    token_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # ISO-8601 string; nullable for non-expiring API keys

    # ── Relationship ──────────────────────────────────────────────────────────
    integration: Mapped[Integration] = relationship(
        "Integration", back_populates="credential"
    )

    __table_args__ = (
        Index("ix_credentials_integration_id", "integration_id"),
    )

    def __repr__(self) -> str:
        return f"<Credential id={self.id!r} integration_id={self.integration_id!r}>"
