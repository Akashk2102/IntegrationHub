"""
app/models/webhook_event.py — Incoming webhook event log.

Concept: Webhook delivery
─────────────────────────
An external service (GitHub, Stripe, Slack) sends an HTTP POST to us when
something happens (PR opened, payment succeeded, message posted).

We MUST:
  1. Respond with 200 within ~5s or the sender will retry
  2. Verify the HMAC signature before trusting the payload
  3. Store the raw payload immediately (before any processing)
  4. Deduplicate events by their external event_id (idempotency)

EventStatus lifecycle:
  RECEIVED → PROCESSING → PROCESSED
                        → FAILED     → (retry) → PROCESSED
                                     → DEAD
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
    from app.models.integration import Integration


class EventStatus(str, enum.Enum):
    RECEIVED   = "received"    # payload saved, not yet processed
    PROCESSING = "processing"  # handler running
    PROCESSED  = "processed"   # handler succeeded
    FAILED     = "failed"      # handler raised exception
    DEAD       = "dead"        # max retries exhausted


class WebhookEvent(Base, TimestampMixin):
    __tablename__ = "webhook_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)

    # ── Source ────────────────────────────────────────────────────────────────
    integration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("integrations.id", ondelete="CASCADE"),
        nullable=False,
    )
    service_name: Mapped[str] = mapped_column(String(100), nullable=False)

    # ── Deduplication ─────────────────────────────────────────────────────────
    # The unique event ID sent by the external service (e.g. GitHub delivery ID,
    # Stripe event ID).  Used for idempotency — same event_id → skip processing.
    external_event_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )

    # ── Event metadata ────────────────────────────────────────────────────────
    event_type: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )  # e.g. "push", "payment_intent.succeeded"

    # ── Payload ───────────────────────────────────────────────────────────────
    # Raw JSON body as received — stored before any processing
    raw_payload: Mapped[str] = mapped_column(Text, nullable=False)

    # HTTP headers from the incoming request (JSON) — needed to verify signature
    headers: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── Signature verification ────────────────────────────────────────────────
    signature_verified: Mapped[bool] = mapped_column(
        default=False, nullable=False
    )

    # ── Status ────────────────────────────────────────────────────────────────
    status: Mapped[EventStatus] = mapped_column(
        SAEnum(EventStatus),
        default=EventStatus.RECEIVED,
        nullable=False,
    )
    retry_count: Mapped[int] = mapped_column(default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── Relationships ─────────────────────────────────────────────────────────
    integration: Mapped[Integration] = relationship(
        "Integration", back_populates="webhook_events"
    )

    # ── Indexes ───────────────────────────────────────────────────────────────
    __table_args__ = (
        Index("ix_webhook_events_integration_id", "integration_id"),
        Index("ix_webhook_events_external_event_id", "external_event_id"),
        Index("ix_webhook_events_status", "status"),
        Index("ix_webhook_events_created_at", "created_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<WebhookEvent id={self.id!r} type={self.event_type!r} "
            f"status={self.status!r}>"
        )
