"""
app/services/retry_service.py — Exponential Backoff, Jitter & Retry History Engine.

Concepts taught:
• Transient vs Permanent Failures:
    - Transient: 429 (Rate Limit), 500, 502, 503, 504, timeouts, connection errors → RETRY
    - Permanent: 400, 401, 403, 404, 422 → DO NOT retry automatically
• Exponential Backoff with Jitter:
    delay = min(max_delay, base_delay * 2^(attempt - 1)) + random_jitter
    Jitter prevents the "thundering herd" problem when many clients recover together.
• Retry-After Respect:
    If an upstream API returns HTTP 429 with `Retry-After: 5`, honor that delay.
• Dead-Letter State (DEAD):
    Once max_attempts are exhausted, mark the request DEAD for operator inspection.
"""
import asyncio
import json
import random
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.connectors.base import get_header_ci
from app.connectors.registry import get_connector
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import get_logger
from app.core.rate_limiter import RateLimiter
from app.models.api_request import ApiRequest, RequestStatus
from app.models.integration import AuthType, Integration, IntegrationStatus
from app.models.retry_log import RetryLog, RetryOutcome
from app.schemas.request import ExecuteRequestResponse, RetryLogResponse
from app.services.credential_service import CredentialService
from app.services.oauth_service import OAuthService

logger = get_logger(__name__)
settings = get_settings()

# HTTP status codes considered transient and safe to retry automatically
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


@dataclass
class AttemptResult:
    """Normalized outcome of a single HTTP request attempt."""
    status_code: int
    headers: dict[str, str]
    body_text: str | None
    body_parsed: Any
    duration_ms: int
    success: bool
    retryable: bool
    error_message: str | None = None
    retry_after_header: str | None = None


def is_retryable_status(status_code: int | None) -> bool:
    """Return True if *status_code* represents a transient upstream error."""
    return status_code in RETRYABLE_STATUS_CODES if status_code is not None else False


def compute_backoff_ms(
    attempt_number: int,
    base_delay_seconds: float | None = None,
    max_delay_seconds: float | None = None,
    retry_after_header: str | None = None,
    jitter: bool = True,
) -> int:
    """
    Compute wait duration in milliseconds before the next retry attempt.

    attempt_number: 1-based index of the retry (1 => base_delay * 1, 2 => base_delay * 2, ...).
    Honors numeric `Retry-After` header if present, capped by `max_delay_seconds`.
    """
    base = base_delay_seconds if base_delay_seconds is not None else settings.RETRY_BASE_DELAY_SECONDS
    cap = max_delay_seconds if max_delay_seconds is not None else settings.RETRY_MAX_DELAY_SECONDS

    if retry_after_header:
        try:
            retry_after_sec = max(0.0, float(retry_after_header.strip()))
            return int(min(cap, retry_after_sec) * 1000)
        except ValueError:
            pass

    exp_delay = base * (2 ** max(0, attempt_number - 1))
    capped = min(cap, exp_delay)
    if jitter and capped > 0:
        capped += random.uniform(0, capped * 0.25)
        capped = min(cap, capped)
    return int(capped * 1000)


async def dispatch_http_attempt(
    method: str,
    url: str,
    headers: dict[str, str],
    query_params: dict[str, Any] | None = None,
    body_content: str | None = None,
    timeout_seconds: float | None = None,
) -> AttemptResult:
    """Execute one outbound HTTP call with timeout and network-error capture."""
    timeout_sec = timeout_seconds or settings.HTTP_TIMEOUT_SECONDS
    start_time = time.perf_counter()

    async with httpx.AsyncClient(timeout=timeout_sec) as client:
        try:
            response = await client.request(
                method=method,
                url=url,
                headers=headers,
                params=query_params or None,
                content=body_content,
            )
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            resp_headers = dict(response.headers)
            resp_text = response.text
            try:
                resp_parsed = response.json()
            except Exception:
                resp_parsed = resp_text

            if 200 <= response.status_code < 400:
                return AttemptResult(
                    status_code=response.status_code,
                    headers=resp_headers,
                    body_text=resp_text,
                    body_parsed=resp_parsed,
                    duration_ms=duration_ms,
                    success=True,
                    retryable=False,
                )

            retry_after = get_header_ci(resp_headers, "Retry-After")
            return AttemptResult(
                status_code=response.status_code,
                headers=resp_headers,
                body_text=resp_text,
                body_parsed=resp_parsed,
                duration_ms=duration_ms,
                success=False,
                retryable=is_retryable_status(response.status_code),
                error_message=f"External API returned HTTP {response.status_code}",
                retry_after_header=retry_after,
            )

        except httpx.TimeoutException:
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            err_msg = f"Request timed out after {timeout_sec}s"
            err_body = {"error": err_msg}
            return AttemptResult(
                status_code=504,
                headers={},
                body_text=json.dumps(err_body),
                body_parsed=err_body,
                duration_ms=duration_ms,
                success=False,
                retryable=True,
                error_message=err_msg,
            )

        except httpx.RequestError as exc:
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            err_msg = f"Network communication error: {exc}"
            err_body = {"error": err_msg}
            return AttemptResult(
                status_code=502,
                headers={},
                body_text=json.dumps(err_body),
                body_parsed=err_body,
                duration_ms=duration_ms,
                success=False,
                retryable=True,
                error_message=err_msg,
            )


class RetryService:
    """Coordinates automatic exponential-backoff retries and manual request retries."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.credential_service = CredentialService(db)
        self.oauth_service = OAuthService(db)
        self.rate_limiter = RateLimiter()

    async def execute_with_retries(
        self,
        api_req: ApiRequest,
        method: str,
        url: str,
        headers: dict[str, str],
        query_params: dict[str, Any] | None = None,
        body_content: str | None = None,
        max_attempts: int | None = None,
        base_delay_seconds: float | None = None,
    ) -> AttemptResult:
        """
        Execute `api_req` with up to `max_attempts` attempts on transient errors.
        Records a `RetryLog` entry for every attempt.
        """
        total_attempts = max_attempts or settings.RETRY_MAX_ATTEMPTS
        last_result: AttemptResult | None = None
        delay_before_ms = 0

        for attempt in range(1, total_attempts + 1):
            if delay_before_ms > 0:
                await asyncio.sleep(delay_before_ms / 1000.0)

            result = await dispatch_http_attempt(
                method=method,
                url=url,
                headers=headers,
                query_params=query_params,
                body_content=body_content,
            )
            last_result = result

            if result.success:
                outcome = RetryOutcome.SUCCESS
            elif not result.retryable or attempt < total_attempts:
                outcome = RetryOutcome.FAILED
            else:
                outcome = RetryOutcome.DEAD

            log = RetryLog(
                api_request_id=api_req.id,
                attempt_number=attempt,
                response_status_code=result.status_code,
                duration_ms=result.duration_ms,
                delay_before_ms=delay_before_ms,
                outcome=outcome,
                error_message=result.error_message,
            )
            self.db.add(log)

            api_req.retry_count = attempt - 1
            api_req.response_status_code = result.status_code
            api_req.response_headers = json.dumps(result.headers)
            api_req.response_body = result.body_text
            api_req.duration_ms = result.duration_ms
            api_req.error_message = result.error_message

            if result.success:
                api_req.status = RequestStatus.SUCCESS
                await self.db.commit()
                return result

            if not result.retryable:
                api_req.status = RequestStatus.FAILED
                await self.db.commit()
                logger.info(
                    "non_retryable_error_stopping",
                    request_id=api_req.id,
                    status_code=result.status_code,
                )
                return result

            if attempt == total_attempts:
                api_req.status = RequestStatus.DEAD
                await self.db.commit()
                logger.warning(
                    "request_exhausted_retries_dead",
                    request_id=api_req.id,
                    attempts=attempt,
                    status_code=result.status_code,
                )
                return result

            # Schedule next backoff delay
            delay_before_ms = compute_backoff_ms(
                attempt_number=attempt,
                base_delay_seconds=base_delay_seconds,
                retry_after_header=result.retry_after_header,
            )
            await self.db.commit()
            logger.info(
                "scheduling_retry",
                request_id=api_req.id,
                next_attempt=attempt + 1,
                delay_ms=delay_before_ms,
                status_code=result.status_code,
            )

        assert last_result is not None
        return last_result

    async def retry_failed_request(
        self, user_id: str, request_id: str
    ) -> ExecuteRequestResponse:
        """
        Manually retry a previously FAILED or DEAD ApiRequest.
        Refreshes auth headers dynamically and records a new RetryLog attempt.
        """
        stmt = (
            select(ApiRequest)
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(Integration.user_id == user_id, ApiRequest.id == request_id)
            .options(selectinload(ApiRequest.retry_logs))
        )
        res = await self.db.execute(stmt)
        api_req = res.scalar_one_or_none()
        if not api_req:
            raise NotFoundError(f"API request '{request_id}' not found.")

        if api_req.status == RequestStatus.SUCCESS:
            raise ValidationError(
                f"API request '{request_id}' already succeeded and cannot be retried."
            )

        integration = await self.db.get(Integration, api_req.integration_id)
        if not integration or integration.status != IntegrationStatus.ACTIVE:
            raise ValidationError("Parent integration must be active to retry this request.")

        # Enforce per-integration rate limit before dispatching
        config_dict = json.loads(integration.config) if integration.config else {}
        rate_limit = config_dict.get("rate_limit_per_minute")
        await self.rate_limiter.enforce(
            scope=f"integration:{integration.id}",
            limit=rate_limit,
        )

        # Resolve fresh credentials & merge stored non-auth headers
        connector = get_connector(integration.service_name)
        if integration.auth_type == AuthType.OAUTH2:
            token = await self.oauth_service.get_valid_access_token(integration.id)
            credentials = {"access_token": token}
        else:
            credentials = await self.credential_service.get_decrypted_credential(integration.id)

        stored_headers = json.loads(api_req.request_headers) if api_req.request_headers else {}
        stored_headers.pop("Authorization", None)
        merged_headers = {**stored_headers, **connector.build_auth_headers(credentials)}

        result = await dispatch_http_attempt(
            method=api_req.method,
            url=api_req.url,
            headers=merged_headers,
            body_content=api_req.request_body,
        )

        next_attempt_num = len(api_req.retry_logs) + 1
        api_req.retry_count = api_req.retry_count + 1
        api_req.response_status_code = result.status_code
        api_req.response_headers = json.dumps(result.headers)
        api_req.response_body = result.body_text
        api_req.duration_ms = result.duration_ms
        api_req.error_message = result.error_message

        if result.success:
            api_req.status = RequestStatus.SUCCESS
            outcome = RetryOutcome.SUCCESS
        elif api_req.retry_count >= settings.RETRY_MAX_ATTEMPTS:
            api_req.status = RequestStatus.DEAD
            outcome = RetryOutcome.DEAD
        else:
            api_req.status = RequestStatus.FAILED
            outcome = RetryOutcome.FAILED

        log = RetryLog(
            api_request_id=api_req.id,
            attempt_number=next_attempt_num,
            response_status_code=result.status_code,
            duration_ms=result.duration_ms,
            delay_before_ms=0,
            outcome=outcome,
            error_message=result.error_message,
        )
        self.db.add(log)
        await self.db.commit()

        logger.info(
            "manual_request_retried",
            request_id=api_req.id,
            attempt=next_attempt_num,
            outcome=outcome.value,
            status_code=result.status_code,
        )

        return ExecuteRequestResponse(
            request_id=api_req.id,
            status_code=result.status_code,
            headers=result.headers,
            body=result.body_parsed,
            retry_count=api_req.retry_count,
            duration_ms=result.duration_ms,
            status=api_req.status,
        )

    async def list_retry_logs(
        self, user_id: str, request_id: str
    ) -> list[RetryLogResponse]:
        """Return ordered per-attempt retry history for a specific request."""
        stmt = (
            select(ApiRequest)
            .join(Integration, ApiRequest.integration_id == Integration.id)
            .where(Integration.user_id == user_id, ApiRequest.id == request_id)
            .options(selectinload(ApiRequest.retry_logs))
        )
        res = await self.db.execute(stmt)
        api_req = res.scalar_one_or_none()
        if not api_req:
            raise NotFoundError(f"API request '{request_id}' not found.")

        ordered = sorted(api_req.retry_logs, key=lambda entry: entry.attempt_number)
        return [RetryLogResponse.model_validate(entry) for entry in ordered]
