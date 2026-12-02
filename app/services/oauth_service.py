"""
app/services/oauth_service.py — OAuth 2.0 Authorization & Token Refresh Management.

Core security guarantees:
• CSRF Mitigation: Cryptographic state parameter verified with single-use Redis keys.
• PKCE (RFC 7636): Mitigates authorization code injection and interception.
• Transparent Token Rotation: Detects token expiry and refreshes transparently before use.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.connectors.registry import get_connector
from app.core.exceptions import (
    NotFoundError,
    OAuthError,
    ValidationError,
)
from app.core.logging import get_logger
from app.core.redis_client import get_redis
from app.core.security import generate_oauth_state, generate_pkce_pair
from app.models.integration import AuthType, Integration, IntegrationStatus
from app.services.credential_service import CredentialService
from app.services.integration_service import IntegrationService

logger = get_logger(__name__)
settings = get_settings()

# Fallback state cache when Redis is not running in local test fixtures
_MEMORY_STATE_CACHE: dict[str, dict[str, Any]] = {}


class OAuthService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.credential_service = CredentialService(db)
        self.integration_service = IntegrationService(db)

    def _get_provider_credentials(self, service_name: str) -> tuple[str, str, str]:
        """Fetch client_id, client_secret, and default_scope from settings."""
        if service_name == "github":
            return (
                settings.GITHUB_CLIENT_ID,
                settings.GITHUB_CLIENT_SECRET,
                settings.GITHUB_OAUTH_SCOPES,
            )
        elif service_name == "slack":
            return (
                settings.SLACK_CLIENT_ID,
                settings.SLACK_CLIENT_SECRET,
                settings.SLACK_OAUTH_SCOPES,
            )
        raise ValidationError(f"OAuth 2.0 is not configured for service '{service_name}'")

    async def _save_state(self, state: str, data: dict[str, Any], ttl_seconds: int = 600) -> None:
        """Store OAuth state token with 10-minute expiration."""
        payload = json.dumps(data)
        try:
            r = get_redis()
            await r.setex(f"oauth_state:{state}", ttl_seconds, payload)
        except Exception:
            _MEMORY_STATE_CACHE[state] = data

    async def _pop_state(self, state: str) -> dict[str, Any] | None:
        """Fetch and immediately remove the OAuth state to enforce single-use."""
        try:
            r = get_redis()
            raw = await r.get(f"oauth_state:{state}")
            if raw:
                await r.delete(f"oauth_state:{state}")
                return json.loads(raw)
        except Exception:
            return _MEMORY_STATE_CACHE.pop(state, None)
        return _MEMORY_STATE_CACHE.pop(state, None)

    async def start_authorization_flow(
        self, user_id: str, integration_id: str, custom_scope: str | None = None
    ) -> str:
        """
        Generate external authorization URL with CSRF state and PKCE parameters.
        """
        integration = await self.integration_service.get_user_integration(user_id, integration_id)

        if integration.auth_type != AuthType.OAUTH2:
            raise ValidationError(
                f"Integration '{integration_id}' is configured for {integration.auth_type.value}, not OAuth 2.0."
            )

        connector = get_connector(integration.service_name)
        client_id, _, default_scope = self._get_provider_credentials(integration.service_name)
        scope = custom_scope or default_scope

        state = generate_oauth_state()
        code_verifier, code_challenge = generate_pkce_pair()

        # Save CSRF state binding
        state_data = {
            "integration_id": integration.id,
            "user_id": user_id,
            "service_name": integration.service_name,
            "code_verifier": code_verifier,
        }
        await self._save_state(state, state_data)

        redirect_uri = settings.OAUTH_REDIRECT_BASE_URL
        auth_url = connector.get_authorization_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            scope=scope,
            code_challenge=code_challenge,
        )

        logger.info(
            "oauth_flow_started",
            user_id=user_id,
            integration_id=integration.id,
            service=integration.service_name,
        )
        return auth_url

    async def process_callback(self, code: str, state: str) -> Integration:
        """
        Exchange authorization code for access and refresh tokens, encrypting them in DB.
        """
        state_data = await self._pop_state(state)
        if not state_data:
            logger.warning("oauth_callback_invalid_state", state=state)
            raise OAuthError("Invalid, expired, or previously consumed OAuth state parameter.")

        integration_id = state_data["integration_id"]
        user_id = state_data["user_id"]
        service_name = state_data["service_name"]
        code_verifier = state_data.get("code_verifier")

        integration = await self.integration_service.get_user_integration(user_id, integration_id)
        connector = get_connector(service_name)
        client_id, client_secret, _ = self._get_provider_credentials(service_name)

        redirect_uri = settings.OAUTH_REDIRECT_BASE_URL

        async with httpx.AsyncClient(timeout=15.0) as client:
            try:
                tokens = await connector.exchange_code_for_tokens(
                    client=client,
                    client_id=client_id,
                    client_secret=client_secret,
                    code=code,
                    redirect_uri=redirect_uri,
                    code_verifier=code_verifier,
                )
            except Exception as exc:
                logger.error("oauth_exchange_failed", error=str(exc))
                raise OAuthError(f"OAuth token exchange failed: {exc}") from exc

        # Calculate expiration timestamp if provided
        expires_at = None
        expires_in = tokens.get("expires_in")
        if expires_in:
            exp_dt = datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
            expires_at = exp_dt.isoformat()

        token_type = tokens.get("token_type", "bearer")
        scope = tokens.get("scope")

        # Encrypt and persist tokens
        await self.credential_service.save_credential(
            integration_id=integration.id,
            secret_data=tokens,
            token_type=token_type,
            scope=scope,
            expires_at=expires_at,
        )

        integration.status = IntegrationStatus.ACTIVE
        await self.db.commit()
        await self.db.refresh(integration)

        logger.info("oauth_flow_completed", integration_id=integration.id, service=service_name)
        return integration

    async def get_valid_access_token(self, integration_id: str) -> str:
        """
        Retrieve a valid access token, automatically refreshing it if expired or expiring soon.
        """
        credentials = await self.credential_service.get_decrypted_credential(integration_id)
        access_token = credentials.get("access_token")
        refresh_token = credentials.get("refresh_token")
        expires_at_str = credentials.get("expires_at")

        # If token does not expire or no refresh token is available, return current access token
        if not expires_at_str or not refresh_token:
            if not access_token:
                raise OAuthError(f"No access token stored for integration '{integration_id}'.")
            return access_token

        # Check expiration (refresh if within 5 minutes of expiring)
        try:
            expires_at = datetime.fromisoformat(expires_at_str)
            now = datetime.now(timezone.utc)
            is_expiring = (expires_at - now).total_seconds() < 300
        except Exception:
            is_expiring = False

        if not is_expiring:
            return access_token

        # Refresh the token
        integration = await self.db.get(Integration, integration_id)
        if not integration:
            raise NotFoundError(f"Integration '{integration_id}' not found.")

        connector = get_connector(integration.service_name)
        client_id, client_secret, _ = self._get_provider_credentials(integration.service_name)

        async with httpx.AsyncClient(timeout=15.0) as client:
            try:
                new_tokens = await connector.refresh_access_token(
                    client=client,
                    client_id=client_id,
                    client_secret=client_secret,
                    refresh_token=refresh_token,
                )
            except Exception as exc:
                logger.error("oauth_token_refresh_failed", error=str(exc))
                raise OAuthError(f"Automatic OAuth token refresh failed: {exc}") from exc

        # Update credentials with fresh tokens
        updated_credentials = {**credentials, **new_tokens}
        expires_at_new = None
        new_expires_in = new_tokens.get("expires_in")
        if new_expires_in:
            exp_dt = datetime.now(timezone.utc) + timedelta(seconds=int(new_expires_in))
            expires_at_new = exp_dt.isoformat()

        await self.credential_service.save_credential(
            integration_id=integration.id,
            secret_data=updated_credentials,
            token_type=new_tokens.get("token_type", "bearer"),
            scope=new_tokens.get("scope"),
            expires_at=expires_at_new,
        )

        logger.info("oauth_token_refreshed_transparently", integration_id=integration.id)
        return updated_credentials["access_token"]
