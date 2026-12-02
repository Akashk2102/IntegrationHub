"""
app/core/exceptions.py — Custom exception hierarchy for IntegrationHub.

All domain errors inherit from IntegrationHubError so callers can catch
the base class when they don't care about the specific sub-type.
"""
from http import HTTPStatus


class IntegrationHubError(Exception):
    """Root exception for all application-level errors."""

    status_code: int = HTTPStatus.INTERNAL_SERVER_ERROR
    detail: str = "An unexpected error occurred."

    def __init__(self, detail: str | None = None, status_code: int | None = None):
        self.detail = detail or self.__class__.detail
        self.status_code = status_code or self.__class__.status_code
        super().__init__(self.detail)


# ── Authentication & authorisation ───────────────────────────────────────────

class AuthenticationError(IntegrationHubError):
    status_code = HTTPStatus.UNAUTHORIZED
    detail = "Authentication failed."


class PermissionDeniedError(IntegrationHubError):
    status_code = HTTPStatus.FORBIDDEN
    detail = "You do not have permission to perform this action."


class TokenExpiredError(AuthenticationError):
    detail = "Token has expired."


class InvalidTokenError(AuthenticationError):
    detail = "Token is invalid."


# ── Resources ─────────────────────────────────────────────────────────────────

class NotFoundError(IntegrationHubError):
    status_code = HTTPStatus.NOT_FOUND
    detail = "Resource not found."


class ConflictError(IntegrationHubError):
    status_code = HTTPStatus.CONFLICT
    detail = "Resource already exists."


# ── Integration / external API ────────────────────────────────────────────────

class IntegrationNotFoundError(NotFoundError):
    detail = "Integration not found."


class CredentialError(IntegrationHubError):
    status_code = HTTPStatus.BAD_REQUEST
    detail = "Credential operation failed."


class OAuthError(IntegrationHubError):
    status_code = HTTPStatus.BAD_REQUEST
    detail = "OAuth flow failed."


class ExternalAPIError(IntegrationHubError):
    """Raised when an external service returns a non-2xx response."""

    status_code = HTTPStatus.BAD_GATEWAY
    detail = "External API request failed."

    def __init__(
        self,
        detail: str | None = None,
        external_status_code: int | None = None,
        service_name: str | None = None,
    ):
        super().__init__(detail)
        self.external_status_code = external_status_code
        self.service_name = service_name


class RateLimitError(IntegrationHubError):
    status_code = HTTPStatus.TOO_MANY_REQUESTS
    detail = "Rate limit exceeded."


class TimeoutError(IntegrationHubError):
    status_code = HTTPStatus.GATEWAY_TIMEOUT
    detail = "External API request timed out."


# ── Webhooks ──────────────────────────────────────────────────────────────────

class WebhookSignatureError(IntegrationHubError):
    status_code = HTTPStatus.UNAUTHORIZED
    detail = "Webhook signature verification failed."


class DuplicateEventError(IntegrationHubError):
    status_code = HTTPStatus.OK   # 200 so sender doesn't retry
    detail = "Event already processed (idempotent)."


# ── Data & validation ─────────────────────────────────────────────────────────

class TransformationError(IntegrationHubError):
    status_code = HTTPStatus.UNPROCESSABLE_ENTITY
    detail = "Data transformation failed."


class ValidationError(IntegrationHubError):
    status_code = HTTPStatus.UNPROCESSABLE_ENTITY
    detail = "Payload validation failed."
