"""
app/schemas/monitor.py — Pydantic schemas for Monitoring & Dashboard Metrics.
"""
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.api_request import RequestStatus
from app.models.integration import AuthType, IntegrationStatus
from app.schemas.request import ApiRequestSummary


class MonitorSummaryResponse(BaseModel):
    """High-level platform health and volume summary for the authenticated user."""

    total_integrations: int
    active_integrations: int
    error_integrations: int
    pending_integrations: int
    total_requests: int
    successful_requests: int
    failed_requests: int
    dead_requests: int
    success_rate_pct: float
    avg_latency_ms: float
    total_retries: int
    total_webhooks: int
    processed_webhooks: int
    failed_webhooks: int


class IntegrationHealthItem(BaseModel):
    """Per-integration operational health and activity metrics."""

    id: str
    service_name: str
    display_name: str | None = None
    auth_type: AuthType
    status: IntegrationStatus
    has_credential: bool
    has_webhook_secret: bool
    total_requests: int
    failed_requests: int
    success_rate_pct: float
    avg_latency_ms: float
    last_request_status: RequestStatus | None = None
    last_request_at: datetime | None = None
    total_webhooks: int


class StatusCodeCount(BaseModel):
    """Distribution count for a specific HTTP response status code."""

    status_code: int
    count: int


class RequestStatsResponse(BaseModel):
    """Detailed request volume, status code distribution, and recent failure breakdown."""

    total_requests: int
    total_retry_attempts: int
    status_code_breakdown: list[StatusCodeCount] = Field(default_factory=list)
    recent_failures: list[ApiRequestSummary] = Field(default_factory=list)
