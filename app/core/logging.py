"""
app/core/logging.py — Structured JSON logging via structlog.

Usage anywhere in the app:
    from app.core.logging import get_logger
    logger = get_logger(__name__)
    logger.info("user_registered", user_id=str(user.id), email=user.email)

Logs are JSON in production and colourised text in development.
NEVER log raw credentials, tokens, or secrets — redact them first.
"""
import logging
import sys
from typing import Any

import structlog
from structlog.types import EventDict, Processor

from app.config import get_settings

# ── Sensitive key redaction ───────────────────────────────────────────────────

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "credential",
        "private_key",
        "client_secret",
        "authorization",
    }
)


def _redact_sensitive(
    logger: Any, method: str, event_dict: EventDict
) -> EventDict:
    """Replace values whose key looks sensitive with '[REDACTED]'."""
    for key in list(event_dict.keys()):
        if any(sensitive in key.lower() for sensitive in _SENSITIVE_KEYS):
            event_dict[key] = "[REDACTED]"
    return event_dict


# ── Configure structlog ───────────────────────────────────────────────────────

def configure_logging() -> None:
    """Call once at application startup."""
    settings = get_settings()
    is_production = settings.ENVIRONMENT == "production"

    shared_processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,          # request-scoped context
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        _redact_sensitive,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    if is_production:
        # Machine-parseable JSON for log aggregation (Datadog, ELK, Cloud Logging)
        renderer: Processor = structlog.processors.JSONRenderer()
    else:
        # Human-friendly coloured output for local development
        renderer = structlog.dev.ConsoleRenderer(colors=True)

    structlog.configure(
        processors=shared_processors + [renderer],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.DEBUG if settings.DEBUG else logging.INFO
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Also configure stdlib logging so uvicorn / SQLAlchemy logs flow through
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=logging.DEBUG if settings.DEBUG else logging.INFO,
    )


def get_logger(name: str) -> structlog.BoundLogger:
    """Return a module-level bound logger."""
    return structlog.get_logger(name)
