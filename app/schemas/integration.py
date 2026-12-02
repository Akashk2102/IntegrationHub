"""
app/schemas/integration.py — Pydantic models for Integration CRUD and metadata.

Security principle:
• Never expose raw secrets or credentials in Integration responses.
• Expose only `has_credential: bool` and safe service metadata.
"""
import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.integration import AuthType, IntegrationStatus


# ── Metadata ──────────────────────────────────────────────────────────────────

class ServiceMetadataResponse(BaseModel):
    """Metadata describing a supported external service connector."""
    service_name: str
    display_name: str
    description: str
    default_base_url: str
    supported_auth_types: list[AuthType]
    docs_url: str | None = None


# ── Requests ──────────────────────────────────────────────────────────────────

class IntegrationCreate(BaseModel):
    """Payload to create a new external service integration."""
    service_name: str = Field(..., description="Service identifier, e.g. 'github', 'stripe', 'slack'")
    display_name: str | None = Field(None, max_length=255, description="Custom label for this connection")
    auth_type: AuthType = Field(..., description="Authentication method (oauth2, api_key, basic)")
    config: dict[str, Any] | None = Field(default_factory=dict, description="Service-specific configuration options")
    api_key: str | None = Field(None, description="Optional API key for immediate credential creation")
    webhook_secret: str | None = Field(None, description="Optional HMAC secret for verifying inbound webhooks")


class IntegrationUpdate(BaseModel):
    """Payload to update an integration's configuration or label."""
    display_name: str | None = None
    config: dict[str, Any] | None = None
    status: IntegrationStatus | None = None
    webhook_secret: str | None = Field(None, description="Set or rotate encrypted webhook signing secret")


# ── Responses ─────────────────────────────────────────────────────────────────

class IntegrationResponse(BaseModel):
    """Safe integration response. Credential secrets are never included."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    service_name: str
    display_name: str | None
    auth_type: AuthType
    status: IntegrationStatus
    config: dict[str, Any] | None = None
    has_credential: bool = False
    has_webhook_secret: bool = False
    created_at: datetime
    updated_at: datetime

    @field_validator("config", mode="before")
    @classmethod
    def parse_config_json(cls, v: Any) -> dict[str, Any] | None:
        if isinstance(v, str):
            try:
                return json.loads(v)
            except Exception:
                return {}
        return v or {}


class ConnectionTestResult(BaseModel):
    """Result of pinging the external API with the integration's credentials."""
    success: bool
    message: str
    status: IntegrationStatus
