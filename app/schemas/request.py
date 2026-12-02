"""
app/schemas/request.py — Pydantic models for outbound API execution and auditing.

Enforces:
• HTTP method validation (GET, POST, PUT, PATCH, DELETE)
• Path and query parameter structure
• Execution response schema with latency benchmarking and audit request_id
"""
import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.api_request import RequestStatus
from app.models.retry_log import RetryOutcome
from app.schemas.transform import TransformConfig


# ── Execution Request ─────────────────────────────────────────────────────────

class ExecuteRequestInput(BaseModel):
    """Payload to execute an outbound API request through an active integration."""
    integration_id: str = Field(..., description="Target integration ID")
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = Field(
        "GET", description="HTTP request method"
    )
    path: str = Field(
        "", description="Relative API path, e.g. '/user' or '/v1/charges'"
    )
    headers: dict[str, str] = Field(
        default_factory=dict, description="Custom request headers"
    )
    query_params: dict[str, Any] = Field(
        default_factory=dict, description="URL query string parameters"
    )
    body: dict[str, Any] | list[Any] | str | None = Field(
        None, description="Request payload (JSON or text)"
    )
    idempotency_key: str | None = Field(
        None, description="Optional unique key to deduplicate idempotent requests"
    )
    request_transform: TransformConfig | None = Field(
        None, description="Optional transformation rules/template applied to outbound body"
    )
    response_transform: TransformConfig | None = Field(
        None, description="Optional transformation rules/template applied to response body"
    )
    auto_retry: bool = Field(
        False, description="Automatically retry transient errors (429/5xx/timeouts) with exponential backoff"
    )
    max_retries: int | None = Field(
        None, ge=1, le=10, description="Override max retry attempts when auto_retry is enabled"
    )


# ── Execution Response ────────────────────────────────────────────────────────

class ExecuteRequestResponse(BaseModel):
    """Immediate response from executing the outbound API request."""
    request_id: str
    status_code: int
    headers: dict[str, str]
    body: Any = None
    raw_body: Any = None
    transformed: bool = False
    replayed: bool = False
    retry_count: int = 0
    duration_ms: int
    status: RequestStatus


class RetryLogResponse(BaseModel):
    """Single attempt record from the retry engine."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    api_request_id: str
    attempt_number: int
    response_status_code: int | None = None
    duration_ms: int | None = None
    delay_before_ms: int | None = None
    outcome: RetryOutcome
    error_message: str | None = None
    created_at: datetime


# ── Audit History Listing & Detail ────────────────────────────────────────────

class ApiRequestSummary(BaseModel):
    """Compact request summary for dashboard request tables."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    integration_id: str
    service_name: str | None = None
    method: str
    url: str
    status: RequestStatus
    response_status_code: int | None = None
    duration_ms: int | None = None
    retry_count: int = 0
    created_at: datetime


class ApiRequestDetail(BaseModel):
    """Full audit log entry with complete request & response payloads."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    integration_id: str
    idempotency_key: str | None = None
    method: str
    url: str
    request_headers: dict[str, str] | None = None
    request_body: Any = None
    response_status_code: int | None = None
    response_headers: dict[str, str] | None = None
    response_body: Any = None
    duration_ms: int | None = None
    status: RequestStatus
    retry_count: int = 0
    error_message: str | None = None
    retry_logs: list[RetryLogResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    @field_validator("request_headers", "response_headers", mode="before")
    @classmethod
    def parse_headers_json(cls, v: Any) -> dict[str, str] | None:
        if isinstance(v, str):
            try:
                return json.loads(v)
            except Exception:
                return {}
        return v

    @field_validator("request_body", "response_body", mode="before")
    @classmethod
    def parse_body_json(cls, v: Any) -> Any:
        if isinstance(v, str):
            try:
                return json.loads(v)
            except Exception:
                return v
        return v
