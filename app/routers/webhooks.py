"""
app/routers/webhooks.py — Webhook Ingestion & Event History Endpoints.

Routes:
  GET  /api/v1/webhooks/events                  — List webhook events (authenticated)
  GET  /api/v1/webhooks/events/{event_id}       — Get specific event detail (authenticated)
  POST /api/v1/webhooks/{service}/{integration_id} — Public inbound webhook receiver
"""
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_active_user
from app.models.user import User
from app.models.webhook_event import EventStatus
from app.schemas.webhook import (
    WebhookEventDetail,
    WebhookEventSummary,
    WebhookIngestResponse,
)
from app.services.webhook_service import WebhookService

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


@router.get(
    "/events",
    response_model=list[WebhookEventSummary],
    summary="List webhook event history",
)
async def list_webhook_events(
    integration_id: str | None = Query(None, description="Filter by integration ID"),
    event_status: EventStatus | None = Query(None, alias="status", description="Filter by event status"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> list[WebhookEventSummary]:
    """List received webhook events for integrations owned by the current user."""
    service = WebhookService(db)
    return await service.list_events(
        user_id=current_user.id,
        integration_id=integration_id,
        status=event_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/events/{event_id}",
    response_model=WebhookEventDetail,
    summary="Get webhook event details",
)
async def get_webhook_event(
    event_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> WebhookEventDetail:
    """Retrieve raw payload, headers, and status for a specific webhook event."""
    service = WebhookService(db)
    return await service.get_event_detail(current_user.id, event_id)


@router.post(
    "/{service}/{integration_id}",
    response_model=WebhookIngestResponse,
    summary="Receive an inbound webhook event",
)
async def receive_webhook(
    service: str,
    integration_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> WebhookIngestResponse:
    """
    Public ingestion endpoint called by external providers (GitHub, Stripe, Slack).
    Reads raw request bytes to verify HMAC signatures accurately before parsing JSON.
    """
    raw_body = await request.body()
    headers = dict(request.headers)
    svc = WebhookService(db)
    return await svc.ingest_webhook(
        service_name=service,
        integration_id=integration_id,
        raw_body=raw_body,
        headers=headers,
    )
