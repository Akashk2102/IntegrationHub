"""
app/routers/monitor.py — Integration Monitoring & Observability Endpoints.

Routes:
  GET /api/v1/monitor/summary          — High-level KPIs (connected services, success rate)
  GET /api/v1/monitor/integrations     — Per-integration health status
  GET /api/v1/monitor/requests/stats   — Request volume, status codes, and error breakdown
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_active_user
from app.models.user import User
from app.schemas.monitor import (
    IntegrationHealthItem,
    MonitorSummaryResponse,
    RequestStatsResponse,
)
from app.services.monitor_service import MonitorService

router = APIRouter(prefix="/monitor", tags=["Monitoring"])


@router.get(
    "/summary",
    response_model=MonitorSummaryResponse,
    summary="Get platform monitoring summary",
)
async def get_monitor_summary(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> MonitorSummaryResponse:
    """Return high-level metrics across integrations, API requests, retries, and webhooks."""
    service = MonitorService(db)
    return await service.get_summary(current_user.id)


@router.get(
    "/integrations",
    response_model=list[IntegrationHealthItem],
    summary="Get per-integration health status",
)
async def get_integration_health(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> list[IntegrationHealthItem]:
    """Return operational health, failure rate, and latency stats per integration."""
    service = MonitorService(db)
    return await service.get_integration_health(current_user.id)


@router.get(
    "/requests/stats",
    response_model=RequestStatsResponse,
    summary="Get request status code breakdown & recent failures",
)
async def get_request_stats(
    failure_limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> RequestStatsResponse:
    """Return status code histogram, retry attempt totals, and recent failed requests."""
    service = MonitorService(db)
    return await service.get_request_stats(current_user.id, failure_limit=failure_limit)
