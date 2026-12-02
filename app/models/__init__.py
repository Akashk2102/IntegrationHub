"""
app/models/__init__.py

Import all models here so that:
  1. SQLAlchemy's metadata knows every table (needed by Alembic autogenerate)
  2. Circular import resolution works (all forward references are populated)

Alembic's env.py imports this module, then inspects Base.metadata.
"""
from app.models.base import Base  # noqa: F401 — re-exported for Alembic
from app.models.user import User  # noqa: F401
from app.models.integration import Integration, Credential, IntegrationStatus, AuthType  # noqa: F401
from app.models.api_request import ApiRequest, RequestStatus  # noqa: F401
from app.models.webhook_event import WebhookEvent, EventStatus  # noqa: F401
from app.models.retry_log import RetryLog, RetryOutcome  # noqa: F401

__all__ = [
    "Base",
    "User",
    "Integration",
    "Credential",
    "IntegrationStatus",
    "AuthType",
    "ApiRequest",
    "RequestStatus",
    "WebhookEvent",
    "EventStatus",
    "RetryLog",
    "RetryOutcome",
]
