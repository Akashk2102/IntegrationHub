"""
app/models/retry_log.py — Per-attempt retry history for ApiRequests.

Concept: Why log every attempt separately?
──────────────────────────────────────────
The ApiRequest model tracks the CURRENT state (retry_count, status).
RetryLog records the HISTORY — every individual attempt with its own
timestamp, status code, error, and delay.

This lets the dashboard show:
  Attempt 1 at 10:00:00 → 503 (wait 2s)
  Attempt 2 at 10:00:02 → 503 (wait 4s)
  Attempt 3 at 10:00:06 → 200 ✓

Without this table you'd only know "it succeeded on attempt 3".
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
    from app.models.api_request import ApiRequest


class RetryOutcome(str, enum.Enum):
    SUCCESS = "success"
    FAILED  = "failed"   # this attempt failed; more retries may follow
    DEAD    = "dead"     # this was the final failed attempt


class RetryLog(Base, TimestampMixin):
    __tablename__ = "retry_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)

    api_request_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("api_requests.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Which attempt number is this? (1-based)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)

    # HTTP status code returned (None if network error / timeout)
    response_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Wall-clock time for this attempt
    duration_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # How long the retry engine waited before this attempt (ms)
    delay_before_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    outcome: Mapped[RetryOutcome] = mapped_column(
        SAEnum(RetryOutcome), nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── Relationship ──────────────────────────────────────────────────────────
    api_request: Mapped[ApiRequest] = relationship(
        "ApiRequest", back_populates="retry_logs"
    )

    # ── Indexes ───────────────────────────────────────────────────────────────
    __table_args__ = (
        Index("ix_retry_logs_api_request_id", "api_request_id"),
    )

    def __repr__(self) -> str:
        return (
            f"<RetryLog id={self.id!r} attempt={self.attempt_number} "
            f"outcome={self.outcome!r}>"
        )
