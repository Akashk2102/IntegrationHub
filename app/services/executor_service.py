"""
app/services/executor_service.py — Outbound API Request Execution & Audit Engine.

Capabilities:
• Dynamic credential resolution and transparent OAuth token refresh
• Per-integration rate limiting via Redis / in-memory fallback
• Idempotency-key deduplication & payload conflict detection
• Request & response payload transformation
• Optional automatic retry with exponential backoff & RetryLog auditing
• Complete audit logging to PostgreSQL/SQLite (request/response bodies & headers)
• Multi-tenant access protection
"""
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.connectors.registry import get_connector
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.core.logging import get_logger
from app.core.rate_limiter import RateLimiter
from app.core.redis_client import get_redis
from app.models.api_request import ApiRequest, RequestStatus
from app.models.integration import AuthType, Integration, IntegrationStatus
from app.schemas.request import (
    ApiRequestDetail,
    ApiRequestSummary,
    ExecuteRequestInput,
    ExecuteRequestResponse,
)
from app.schemas.transform import TransformConfig
from app.services.credential_service import CredentialService
from app.services.integration_service import IntegrationService
from app.services.oauth_service import OAuthService
from app.services.retry_service import RetryService, dispatch_http_attempt
from app.services.transformer_service import TransformerService

logger = get_logger(__name__)
settings = get_settings()


class ExecutorService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.integration_service = IntegrationService(db)
        self.credential_service = CredentialService(db)
        self.oauth_service = OAuthService(db)
        self.transformer_service = TransformerService()
        self.rate_limiter = RateLimiter()
        self.retry_service = RetryService(db)

    async def _check_idempotency(
        self,
        integration_id: str,
        idempotency_key: str,
        method: str,
        target_url: str,
        request_body_str: str | None,
        resp_transform_cfg: TransformConfig | None,
    ) -> ExecuteRequestResponse | None:
        """
        Return cached ExecuteRequestResponse if this idempotency_key already ran
        with an identical request fingerprint; raise ConflictError if payload differs.
        """
        stmt = (
            select(ApiRequest)
            .where(
                ApiRequest.integration_id == integration_id,
                ApiRequest.idempotency_key == idempotency_key,
            )
            .order_by(ApiRequest.created_at.desc())
            .limit(1)
        )
        res = await self.db.execute(stmt)
        existing = res.scalar_one_or_none()
        if not existing:
            return None

        if (
            existing.method != method
            or existing.url != target_url
            or existing.request_body != request_body_str
        ):
            raise ConflictError(
                f"Idempotency key '{idempotency_key}' was already used with different request parameters."
            )

        if existing.status == RequestStatus.IN_FLIGHT:
            raise ConflictError(
                f"Request with idempotency key '{idempotency_key}' is currently in flight."
            )

        parsed_body: Any = existing.response_body
        if isinstance(existing.response_body, str):
            try:
                parsed_body = json.loads(existing.response_body)
            except Exception:
                parsed_body = existing.response_body

        final_body = parsed_body
        raw_body = None
        was_transformed = False
        if (
            resp_transform_cfg is not None
            and existing.status == RequestStatus.SUCCESS
            and isinstance(parsed_body, (dict, list))
        ):
            raw_body = parsed_body
            final_body = self.transformer_service.transform(parsed_body, resp_transform_cfg)
            was_transformed = True

        logger.info(
            "idempotent_request_replayed",
            request_id=existing.id,
            integration_id=integration_id,
            idempotency_key=idempotency_key,
        )

        return ExecuteRequestResponse(
            request_id=existing.id,
            status_code=existing.response_status_code or 500,
            headers=json.loads(existing.response_headers) if existing.response_headers else {},
            body=final_body,
            raw_body=raw_body,
            transformed=was_transformed,
            replayed=True,
            retry_count=existing.retry_count,
            duration_ms=existing.duration_ms or 0,
            status=existing.status,
        )

    async def execute_request(
        self, user_id: str, data: ExecuteRequestInput
    ) -> ExecuteRequestResponse:
        """
        Execute an outbound API call through an active integration, recording full audit logs.
        """
        # 1. Fetch and validate integration ownership
        integration = await self.integration_service.get_user_integration(
            user_id, data.integration_id
        )

        if integration.status != IntegrationStatus.ACTIVE:
            raise ValidationError(
                f"Cannot execute request: Integration '{integration.id}' is {integration.status.value}. "
                "Ensure credentials are valid and active."
            )

        connector = get_connector(integration.service_name)
        config_dict = json.loads(integration.config) if integration.config else {}

        # 2. Assemble target URL
        base_url = config_dict.get("base_url") or connector.default_base_url
        if data.path.startswith("http://") or data.path.startswith("https://"):
            target_url = data.path
        else:
            target_url = f"{base_url.rstrip('/')}/{data.path.lstrip('/')}" if data.path else base_url

        # 3. Prepare & optionally transform outbound body content
        req_transform_cfg = data.request_transform
        if req_transform_cfg is None and config_dict.get("request_transform"):
            req_transform_cfg = TransformConfig.model_validate(config_dict["request_transform"])

        effective_body = data.body
        if req_transform_cfg is not None and effective_body is not None:
            effective_body = self.transformer_service.transform(effective_body, req_transform_cfg)

        body_content = None
        request_body_str = None
        if effective_body is not None:
            if isinstance(effective_body, (dict, list)):
                request_body_str = json.dumps(effective_body)
                body_content = request_body_str
            else:
                request_body_str = str(effective_body)
                body_content = request_body_str

        resp_transform_cfg = data.response_transform
        if resp_transform_cfg is None and config_dict.get("response_transform"):
            resp_transform_cfg = TransformConfig.model_validate(config_dict["response_transform"])

        # 4. Idempotency check (before rate limit & outbound HTTP call)
        if data.idempotency_key:
            cached = await self._check_idempotency(
                integration_id=integration.id,
                idempotency_key=data.idempotency_key,
                method=data.method,
                target_url=target_url,
                request_body_str=request_body_str,
                resp_transform_cfg=resp_transform_cfg,
            )
            if cached is not None:
                return cached

        # 5. Enforce per-integration outbound rate limit
        rate_limit = config_dict.get("rate_limit_per_minute")
        await self.rate_limiter.enforce(
            scope=f"integration:{integration.id}",
            limit=rate_limit,
        )

        # 6. Resolve credentials (auto-refreshing OAuth if expired)
        if integration.auth_type == AuthType.OAUTH2:
            access_token = await self.oauth_service.get_valid_access_token(integration.id)
            credentials = {"access_token": access_token}
        else:
            credentials = await self.credential_service.get_decrypted_credential(integration.id)

        # 7. Build headers
        auth_headers = connector.build_auth_headers(credentials)
        merged_headers = {**auth_headers, **data.headers}
        if isinstance(effective_body, (dict, list)) and "Content-Type" not in merged_headers:
            merged_headers["Content-Type"] = "application/json"

        safe_headers_for_log = dict(merged_headers)
        if "Authorization" in safe_headers_for_log:
            safe_headers_for_log["Authorization"] = "[REDACTED]"

        # 8. Record pre-flight audit record
        api_req = ApiRequest(
            integration_id=integration.id,
            idempotency_key=data.idempotency_key,
            method=data.method,
            url=target_url,
            request_headers=json.dumps(safe_headers_for_log),
            request_body=request_body_str,
            status=RequestStatus.IN_FLIGHT,
        )
        self.db.add(api_req)
        await self.db.commit()
        await self.db.refresh(api_req)

        # 9. Dispatch HTTP request (single attempt or exponential backoff retries)
        use_auto_retry = data.auto_retry or bool(config_dict.get("auto_retry"))
        if use_auto_retry:
            max_attempts = data.max_retries or config_dict.get("max_retries")
            result = await self.retry_service.execute_with_retries(
                api_req=api_req,
                method=data.method,
                url=target_url,
                headers=merged_headers,
                query_params=data.query_params or None,
                body_content=body_content,
                max_attempts=max_attempts,
            )
            exec_status = api_req.status
        else:
            result = await dispatch_http_attempt(
                method=data.method,
                url=target_url,
                headers=merged_headers,
                query_params=data.query_params or None,
                body_content=body_content,
            )
            exec_status = RequestStatus.SUCCESS if result.success else RequestStatus.FAILED
            api_req.response_status_code = result.status_code
            api_req.response_headers = json.dumps(result.headers)
            api_req.response_body = result.body_text
            api_req.duration_ms = result.duration_ms
            api_req.status = exec_status
            api_req.error_message = result.error_message
            await self.db.commit()

        # Cache idempotency marker in Redis (best-effort)
        if data.idempotency_key:
            try:
                r = get_redis()
                await r.setex(
                    f"idemp:{integration.id}:{data.idempotency_key}",
                    settings.IDEMPOTENCY_KEY_TTL_SECONDS,
                    api_req.id,
                )
            except Exception:
                pass

        # 10. Apply optional response transformation for caller
        final_body = result.body_parsed
        raw_body = None
        was_transformed = False
        if (
            resp_transform_cfg is not None
            and exec_status == RequestStatus.SUCCESS
            and isinstance(result.body_parsed, (dict, list))
        ):
            raw_body = result.body_parsed
            final_body = self.transformer_service.transform(result.body_parsed, resp_transform_cfg)
            was_transformed = True

        logger.info(
            "api_request_executed",
            request_id=api_req.id,
            integration_id=integration.id,
            method=data.method,
            status=exec_status.value,
            status_code=result.status_code,
            duration_ms=result.duration_ms,
            retry_count=api_req.retry_count,
            transformed=was_transformed,
        )

        return ExecuteRequestResponse(
            request_id=api_req.id,
            status_code=result.status_code,
            headers=result.headers,
            body=final_body,
            raw_body=raw_body,
            transformed=was_transformed,
            replayed=False,
            retry_count=api_req.retry_count,
            duration_ms=result.duration_ms,
            status=exec_status,
        )

    async def list_request_history(
        self,
        user_id: str,
        integration_id: str | None = None,
        status: RequestStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ApiRequestSummary]:
        """Query request history for the user's integrations."""
        stmt = (
            select(ApiRequest, Integration.service_name)
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(Integration.user_id == user_id)
            .order_by(ApiRequest.created_at.desc())
            .limit(limit)
            .offset(offset)
        )

        if integration_id:
            stmt = stmt.where(ApiRequest.integration_id == integration_id)
        if status:
            stmt = stmt.where(ApiRequest.status == status)

        result = await self.db.execute(stmt)
        rows = result.all()

        return [
            ApiRequestSummary(
                id=r.id,
                integration_id=r.integration_id,
                service_name=svc,
                method=r.method,
                url=r.url,
                status=r.status,
                response_status_code=r.response_status_code,
                duration_ms=r.duration_ms,
                retry_count=r.retry_count,
                created_at=r.created_at,
            )
            for r, svc in rows
        ]

    async def get_request_detail(
        self, user_id: str, request_id: str
    ) -> ApiRequestDetail:
        """Fetch complete audit log for a single request ensuring tenant boundary isolation."""
        stmt = (
            select(ApiRequest)
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(Integration.user_id == user_id, ApiRequest.id == request_id)
            .options(selectinload(ApiRequest.retry_logs))
        )
        result = await self.db.execute(stmt)
        req = result.scalar_one_or_none()

        if not req:
            raise NotFoundError(f"API request '{request_id}' not found.")

        return ApiRequestDetail.model_validate(req)
