"""
app/core/middleware.py — Request Correlation & Structured Timing Middleware.

Concepts taught:
• Correlation IDs (`X-Request-ID`):
  Every incoming HTTP request receives a unique ID (or honors the client's
  `X-Request-ID` header).  Binding it to `structlog.contextvars` ensures every
  log emitted during that request automatically includes `request_id=...`
  across routers, services, and connectors without manual parameter passing.
"""
import time
import uuid

import structlog
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.logging import get_logger

logger = get_logger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Binds request_id, method, and path to structlog contextvars per request."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )

        start_time = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            logger.exception(
                "http_request_unhandled_error",
                duration_ms=duration_ms,
                error=str(exc),
            )
            raise
        finally:
            structlog.contextvars.clear_contextvars()

        duration_ms = int((time.perf_counter() - start_time) * 1000)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = str(duration_ms)

        logger.info(
            "http_request_completed",
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        return response
