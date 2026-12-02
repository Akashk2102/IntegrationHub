"""
app/routers/requests.py — Outbound API Request Execution & Audit History.

Routes:
  POST /api/v1/requests           — Execute an API request through an active integration
  GET  /api/v1/requests           — List request execution audit history
  GET  /api/v1/requests/{id}      — Get complete request and response payloads
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_active_user
from app.models.api_request import RequestStatus
from app.models.user import User
from app.schemas.request import (
    ApiRequestDetail,
    ApiRequestSummary,
    ExecuteRequestInput,
    ExecuteRequestResponse,
    RetryLogResponse,
)
from app.services.executor_service import ExecutorService
from app.services.retry_service import RetryService

router = APIRouter(prefix="/requests", tags=["API Requests"])


@router.post(
    "",
    response_model=ExecuteRequestResponse,
    summary="Execute an external API request",
)
async def execute_request(
    data: ExecuteRequestInput,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ExecuteRequestResponse:
    """
    Execute an HTTP request to an external service using the integration's stored credentials.
    Automatically injects authentication, benchmarks latency, and records audit logs.
    """
    service = ExecutorService(db)
    return await service.execute_request(current_user.id, data)


@router.get(
    "",
    response_model=list[ApiRequestSummary],
    summary="List request execution history",
)
async def list_requests(
    integration_id: str | None = Query(None, description="Filter by integration ID"),
    req_status: RequestStatus | None = Query(None, alias="status", description="Filter by status"),
    limit: int = Query(50, ge=1, le=100, description="Max records to return"),
    offset: int = Query(0, ge=0, description="Records offset"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> list[ApiRequestSummary]:
    """Retrieve historical API request executions for the authenticated user's integrations."""
    service = ExecutorService(db)
    return await service.list_request_history(
        user_id=current_user.id,
        integration_id=integration_id,
        status=req_status,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{request_id}",
    response_model=ApiRequestDetail,
    summary="Get request execution details & payload logs",
)
async def get_request(
    request_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ApiRequestDetail:
    """Retrieve full audit detail for an executed API request including payloads."""
    service = ExecutorService(db)
    return await service.get_request_detail(current_user.id, request_id)


@router.post(
    "/{request_id}/retry",
    response_model=ExecuteRequestResponse,
    summary="Manually retry a failed API request",
)
async def retry_request(
    request_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ExecuteRequestResponse:
    """Re-dispatch a previously failed or dead-lettered API request and log the attempt."""
    retry_service = RetryService(db)
    return await retry_service.retry_failed_request(current_user.id, request_id)


@router.get(
    "/{request_id}/retries",
    response_model=list[RetryLogResponse],
    summary="List retry attempt history for a request",
)
async def get_request_retries(
    request_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> list[RetryLogResponse]:
    """Retrieve ordered attempt-by-attempt retry logs for an API request."""
    retry_service = RetryService(db)
    return await retry_service.list_retry_logs(current_user.id, request_id)
