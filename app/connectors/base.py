"""
app/connectors/base.py — Abstract Base Connector contract.

Concepts taught:
• Connector Pattern: Decouples platform core logic from service-specific API details.
• Standardized Lifecycle:
    - Metadata declaration: What auth types does this service support? What are its base URLs?
    - Header preparation: How does this service expect auth to be transmitted?
    - Health check / connection test: How do we verify the credentials are valid?
"""
from abc import ABC, abstractmethod
import hashlib
import hmac
from typing import Any

import httpx

from app.models.integration import AuthType


def get_header_ci(headers: dict[str, str], key: str) -> str | None:
    """Case-insensitive lookup in an HTTP headers mapping."""
    target = key.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


class BaseConnector(ABC):
    """
    Abstract base class for all third-party service connectors.
    Each external API (GitHub, Stripe, Slack, Salesforce, etc.) subclasses this.
    """

    # Service identifier (slug), e.g. "github", "stripe", "slack"
    service_name: str
    display_name: str
    description: str
    default_base_url: str
    supported_auth_types: list[AuthType]
    docs_url: str | None = None

    @abstractmethod
    def build_auth_headers(self, credentials: dict[str, Any]) -> dict[str, str]:
        """
        Transform decrypted credentials into HTTP headers for external requests.
        E.g., {"Authorization": "Bearer ghp_xxx"} or {"Authorization": "Bearer sk_test_xxx"}
        """
        pass

    @abstractmethod
    async def test_connection(
        self,
        client: httpx.AsyncClient,
        base_url: str | None,
        credentials: dict[str, Any],
    ) -> tuple[bool, str]:
        """
        Ping a lightweight verification endpoint to test credential validity.
        Returns:
            (is_valid: bool, message: str)
        """
        pass

    def get_authorization_url(
        self,
        client_id: str,
        redirect_uri: str,
        state: str,
        scope: str | None = None,
        code_challenge: str | None = None,
    ) -> str:
        """Construct the third-party authorization URL for user consent."""
        raise NotImplementedError(f"OAuth 2.0 is not implemented for {self.service_name}")

    async def exchange_code_for_tokens(
        self,
        client: httpx.AsyncClient,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
        code_verifier: str | None = None,
    ) -> dict[str, Any]:
        """Exchange the temporary authorization code for access & refresh tokens."""
        raise NotImplementedError(f"OAuth 2.0 token exchange is not implemented for {self.service_name}")

    async def refresh_access_token(
        self,
        client: httpx.AsyncClient,
        client_id: str,
        client_secret: str,
        refresh_token: str,
    ) -> dict[str, Any]:
        """Obtain a new access token using a valid refresh token."""
        raise NotImplementedError(f"OAuth 2.0 token refresh is not implemented for {self.service_name}")

    # ── Webhook Hooks ─────────────────────────────────────────────────────────

    def verify_webhook_signature(
        self,
        raw_body: bytes,
        headers: dict[str, str],
        secret: str,
    ) -> bool:
        """
        Verify incoming webhook HMAC-SHA256 signature.
        Default checks `X-Webhook-Signature` header (`sha256=<hex>` or `<hex>`).
        Service connectors override this for provider-specific signature schemes.
        """
        sig_header = get_header_ci(headers, "X-Webhook-Signature")
        if not sig_header:
            return False
        provided = sig_header.removeprefix("sha256=")
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, provided)

    def extract_webhook_metadata(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[str | None, str | None]:
        """
        Extract `(external_event_id, event_type)` from incoming webhook payload/headers.
        """
        event_id = get_header_ci(headers, "X-Event-Id") or payload.get("id")
        event_type = get_header_ci(headers, "X-Event-Type") or payload.get("type")
        return (str(event_id) if event_id is not None else None, str(event_type) if event_type is not None else None)
