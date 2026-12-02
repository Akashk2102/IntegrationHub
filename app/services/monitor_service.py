"""
app/services/monitor_service.py — Tenant-Isolated Monitoring & Metrics Aggregator.

Powers:
  • GET /api/v1/monitor/summary
  • GET /api/v1/monitor/integrations
  • GET /api/v1/monitor/requests/stats
"""
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.api_request import ApiRequest, RequestStatus
from app.models.integration import Integration, IntegrationStatus
from app.models.retry_log import RetryLog
from app.models.webhook_event import EventStatus, WebhookEvent
from app.schemas.monitor import (
    IntegrationHealthItem,
    MonitorSummaryResponse,
    RequestStatsResponse,
    StatusCodeCount,
)
from app.schemas.request import ApiRequestSummary


class MonitorService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_summary(self, user_id: str) -> MonitorSummaryResponse:
        """Compute global integration, request, retry, and webhook KPIs for *user_id*."""
        # Integrations breakdown
        int_res = await self.db.execute(
            select(Integration.status, func.count(Integration.id))
            .where(Integration.user_id == user_id)
            .group_by(Integration.status)
        )
        int_counts = {row[0]: row[1] for row in int_res.all()}
        total_int = sum(int_counts.values())

        # Requests breakdown + avg latency
        req_res = await self.db.execute(
            select(
                ApiRequest.status,
                func.count(ApiRequest.id),
                func.avg(ApiRequest.duration_ms),
                func.sum(ApiRequest.retry_count),
            )
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(Integration.user_id == user_id)
            .group_by(ApiRequest.status)
        )
        req_rows = req_res.all()
        req_counts: dict[RequestStatus, int] = {}
        weighted_latency_sum = 0.0
        latency_count = 0
        total_retries = 0
        for st, cnt, avg_ms, retries_sum in req_rows:
            req_counts[st] = cnt
            if avg_ms is not None:
                weighted_latency_sum += float(avg_ms) * cnt
                latency_count += cnt
            total_retries += int(retries_sum or 0)

        total_reqs = sum(req_counts.values())
        success_reqs = req_counts.get(RequestStatus.SUCCESS, 0)
        failed_reqs = req_counts.get(RequestStatus.FAILED, 0)
        dead_reqs = req_counts.get(RequestStatus.DEAD, 0)
        success_rate = round((success_reqs / total_reqs) * 100.0, 2) if total_reqs else 100.0
        avg_latency = round(weighted_latency_sum / latency_count, 2) if latency_count else 0.0

        # Webhooks breakdown
        wh_res = await self.db.execute(
            select(WebhookEvent.status, func.count(WebhookEvent.id))
            .join(Integration, WebhookEvent.integration_id == Integration.id)
            .where(Integration.user_id == user_id)
            .group_by(WebhookEvent.status)
        )
        wh_counts = {row[0]: row[1] for row in wh_res.all()}
        total_wh = sum(wh_counts.values())

        return MonitorSummaryResponse(
            total_integrations=total_int,
            active_integrations=int_counts.get(IntegrationStatus.ACTIVE, 0),
            error_integrations=int_counts.get(IntegrationStatus.ERROR, 0),
            pending_integrations=int_counts.get(IntegrationStatus.PENDING, 0),
            total_requests=total_reqs,
            successful_requests=success_reqs,
            failed_requests=failed_reqs,
            dead_requests=dead_reqs,
            success_rate_pct=success_rate,
            avg_latency_ms=avg_latency,
            total_retries=total_retries,
            total_webhooks=total_wh,
            processed_webhooks=wh_counts.get(EventStatus.PROCESSED, 0),
            failed_webhooks=wh_counts.get(EventStatus.FAILED, 0) + wh_counts.get(EventStatus.DEAD, 0),
        )

    async def get_integration_health(self, user_id: str) -> list[IntegrationHealthItem]:
        """Return health & traffic metrics for each integration owned by *user_id*."""
        int_res = await self.db.execute(
            select(Integration)
            .where(Integration.user_id == user_id)
            .options(selectinload(Integration.credential))
            .order_by(Integration.created_at.desc())
        )
        integrations = int_res.scalars().all()

        items: list[IntegrationHealthItem] = []
        for integration in integrations:
            req_res = await self.db.execute(
                select(ApiRequest)
                .where(ApiRequest.integration_id == integration.id)
                .order_by(ApiRequest.created_at.desc())
            )
            reqs = req_res.scalars().all()
            total_reqs = len(reqs)
            success_reqs = sum(1 for r in reqs if r.status == RequestStatus.SUCCESS)
            failed_reqs = sum(
                1 for r in reqs if r.status in {RequestStatus.FAILED, RequestStatus.DEAD}
            )
            latencies = [r.duration_ms for r in reqs if r.duration_ms is not None]
            avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else 0.0
            success_rate = round((success_reqs / total_reqs) * 100.0, 2) if total_reqs else 100.0

            last_req = reqs[0] if reqs else None

            wh_cnt_res = await self.db.execute(
                select(func.count(WebhookEvent.id)).where(
                    WebhookEvent.integration_id == integration.id
                )
            )
            total_wh = int(wh_cnt_res.scalar_one() or 0)

            items.append(
                IntegrationHealthItem(
                    id=integration.id,
                    service_name=integration.service_name,
                    display_name=integration.display_name,
                    auth_type=integration.auth_type,
                    status=integration.status,
                    has_credential=integration.credential is not None,
                    has_webhook_secret=integration.webhook_secret is not None,
                    total_requests=total_reqs,
                    failed_requests=failed_reqs,
                    success_rate_pct=success_rate,
                    avg_latency_ms=avg_latency,
                    last_request_status=last_req.status if last_req else None,
                    last_request_at=last_req.created_at if last_req else None,
                    total_webhooks=total_wh,
                )
            )
        return items

    async def get_request_stats(
        self, user_id: str, failure_limit: int = 20
    ) -> RequestStatsResponse:
        """Return HTTP status code breakdown and recent failed/dead requests."""
        # Status code distribution
        sc_res = await self.db.execute(
            select(ApiRequest.response_status_code, func.count(ApiRequest.id))
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(
                Integration.user_id == user_id,
                ApiRequest.response_status_code.is_not(None),
            )
            .group_by(ApiRequest.response_status_code)
            .order_by(ApiRequest.response_status_code.asc())
        )
        breakdown = [
            StatusCodeCount(status_code=code, count=cnt)
            for code, cnt in sc_res.all()
        ]

        total_res = await self.db.execute(
            select(func.count(ApiRequest.id))
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(Integration.user_id == user_id)
        )
        total_requests = int(total_res.scalar_one() or 0)

        retry_res = await self.db.execute(
            select(func.count(RetryLog.id))
            .join(ApiRequest, RetryLog.api_request_id == ApiRequest.id)
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(Integration.user_id == user_id)
        )
        total_retry_attempts = int(retry_res.scalar_one() or 0)

        # Recent failures (FAILED or DEAD)
        fail_res = await self.db.execute(
            select(ApiRequest, Integration.service_name)
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(
                Integration.user_id == user_id,
                ApiRequest.status.in_([RequestStatus.FAILED, RequestStatus.DEAD]),
            )
            .order_by(ApiRequest.created_at.desc())
            .limit(failure_limit)
        )
        recent_failures = [
            ApiRequestSummary(
                id=req.id,
                integration_id=req.integration_id,
                service_name=svc,
                method=req.method,
                url=req.url,
                status=req.status,
                response_status_code=req.response_status_code,
                duration_ms=req.duration_ms,
                retry_count=req.retry_count,
                created_at=req.created_at,
            )
            for req, svc in fail_res.all()
        ]

        return RequestStatsResponse(
            total_requests=total_requests,
            total_retry_attempts=total_retry_attempts,
            status_code_breakdown=breakdown,
            recent_failures=recent_failures,
        )
