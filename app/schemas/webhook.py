"""
app/schemas/webhook.py — Pydantic models for inbound webhook ingestion and event history.
"""
import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.webhook_event import EventStatus


class WebhookIngestResponse(BaseModel):
    """Response returned to the external webhook sender."""
    status: str = Field(..., description="processed | duplicate | failed")
    event_id: str
    integration_id: str
    service_name: str
    external_event_id: str | None = None
    event_type: str | None = None
    signature_verified: bool
    duplicate: bool = False
    message: str


class WebhookEventSummary(BaseModel):
    """Compact webhook event entry for dashboard listings."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    integration_id: str
    service_name: str
    external_event_id: str | None = None
    event_type: str | None = None
    signature_verified: bool
    status: EventStatus
    retry_count: int = 0
    created_at: datetime


class WebhookEventDetail(BaseModel):
    """Full webhook event audit log including parsed payload and headers."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    integration_id: str
    service_name: str
    external_event_id: str | None = None
    event_type: str | None = None
    raw_payload: Any
    headers: dict[str, str] | None = None
    signature_verified: bool
    status: EventStatus
    retry_count: int = 0
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("raw_payload", mode="before")
    @classmethod
    def parse_payload_json(cls, v: Any) -> Any:
        if isinstance(v, str):
            try:
                return json.loads(v)
            except Exception:
                return v
        return v

    @field_validator("headers", mode="before")
    @classmethod
    def parse_headers_json(cls, v: Any) -> dict[str, str] | None:
        if isinstance(v, str):
            try:
                return json.loads(v)
            except Exception:
                return {}
        return v
