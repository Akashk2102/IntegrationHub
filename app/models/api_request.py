"""
app/models/api_request.py — Request execution log.

Every outbound API call made through IntegrationHub is recorded here.
This powers the request history dashboard, error analysis, and retry engine.

RequestStatus lifecycle:
  PENDING → IN_FLIGHT → SUCCESS
                      → FAILED   → (retry) → SUCCESS
                                 → (max retries) → DEAD

Design: why store request + response body?
  Debugging integration failures requires seeing the exact payload sent
  and the exact response received.  Stored as TEXT (JSON string).
  Sensitive data in bodies should be masked by the transformer before logging.
"""
from __future__ import annotations

import enum
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, new_uuid

if TYPE_CHECKING:
    from app.models.integration import Integration
    from app.models.retry_log import RetryLog


class RequestStatus(str, enum.Enum):
    PENDING   = "pending"    # queued but not sent yet
    IN_FLIGHT = "in_flight"  # currently being sent
    SUCCESS   = "success"    # 2xx response received
    FAILED    = "failed"     # non-2xx or network error
    DEAD      = "dead"       # max retries exhausted


class ApiRequest(Base, TimestampMixin):
    __tablename__ = "api_requests"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)

    # ── Ownership ─────────────────────────────────────────────────────────────
    integration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("integrations.id", ondelete="CASCADE"),
        nullable=False,
    )

    # ── Idempotency ───────────────────────────────────────────────────────────
    # Client-supplied key to deduplicate retried calls
    idempotency_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )

    # ── Request details ───────────────────────────────────────────────────────
    method: Mapped[str] = mapped_column(String(10), nullable=False)   # GET, POST…
    url: Mapped[str] = mapped_column(Text, nullable=False)
    request_headers: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON
    request_body: Mapped[str | None] = mapped_column(Text, nullable=True)       # JSON

    # ── Response details ──────────────────────────────────────────────────────
    response_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_headers: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)      # JSON

    # ── Timing ────────────────────────────────────────────────────────────────
    duration_ms: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )  # wall-clock time in milliseconds

    # ── Status & retries ─────────────────────────────────────────────────────
    status: Mapped[RequestStatus] = mapped_column(
        SAEnum(RequestStatus),
        default=RequestStatus.PENDING,
        nullable=False,
    )
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── Relationships ─────────────────────────────────────────────────────────
    integration: Mapped[Integration] = relationship(
        "Integration", back_populates="api_requests"
    )
    retry_logs: Mapped[list[RetryLog]] = relationship(
        "RetryLog",
        back_populates="api_request",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    # ── Indexes ───────────────────────────────────────────────────────────────
    __table_args__ = (
        Index("ix_api_requests_integration_id", "integration_id"),
        Index("ix_api_requests_status", "status"),
        Index("ix_api_requests_idempotency_key", "idempotency_key"),
        Index("ix_api_requests_created_at", "created_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<ApiRequest id={self.id!r} method={self.method!r} "
            f"status={self.status!r}>"
        )
