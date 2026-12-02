"""
tests/unit/test_oauth.py — Unit & Integration tests for OAuth 2.0 Authorization Flow.

Tests cover:
• PKCE verifier & challenge calculation (RFC 7636)
• Authorization URL generation with CSRF state
• CSRF state tampering & single-use enforcement
• Mocked authorization code exchange and token persistence
• Transparent token auto-refresh on expiration
"""
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy import event

from app.core.security import generate_pkce_pair
from app.database import Base, get_db
from app.main import app
from app.services.oauth_service import OAuthService


@pytest.fixture
async def test_db_session():
    """Create an isolated SQLite database in memory for OAuth tests."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    @event.listens_for(engine.sync_engine, "connect")
    def enable_sqlite_fk(dbapi_conn, record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async with session_factory() as session:
        yield session

    await engine.dispose()


@pytest.fixture
async def client(test_db_session: AsyncSession):
    """Provide AsyncClient with test database override."""
    async def override_get_db():
        yield test_db_session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def get_auth_headers(client: AsyncClient, email: str = "oauth_user@example.com") -> dict[str, str]:
    await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "SecurePassword123!"},
    )
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "SecurePassword123!"},
    )
    token = login_res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


class TestPKCEAndState:
    def test_pkce_generation(self):
        verifier, challenge = generate_pkce_pair()
        assert len(verifier) >= 43
        assert len(challenge) > 20
        assert "=" not in challenge  # Base64URL without padding


class TestOAuthAuthorizationFlow:
    async def test_start_oauth_flow_github(self, client: AsyncClient):
        headers = await get_auth_headers(client, "gh_auth@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        auth_res = await client.get(
            f"/api/v1/integrations/{int_id}/oauth/authorize",
            headers=headers,
        )
        assert auth_res.status_code == 200
        url = auth_res.json()["authorization_url"]
        assert "https://github.com/login/oauth/authorize" in url
        assert "client_id=" in url
        assert "state=" in url
        assert "redirect_uri=" in url

    async def test_start_oauth_flow_api_key_fails(self, client: AsyncClient):
        headers = await get_auth_headers(client, "apikey_auth@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_test"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        auth_res = await client.get(
            f"/api/v1/integrations/{int_id}/oauth/authorize",
            headers=headers,
        )
        assert auth_res.status_code == 422
        assert "not oauth 2.0" in auth_res.json()["detail"].lower()


class TestOAuthCallback:
    async def test_callback_invalid_state(self, client: AsyncClient):
        res = await client.get(
            "/api/v1/integrations/oauth/callback",
            params={"code": "mock_code", "state": "tampered_or_expired_state"},
        )
        assert res.status_code == 400
        assert "state" in res.json()["detail"].lower()

    async def test_callback_success_flow(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "flow_user@example.com")

        # 1. Create integration
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers,
        )
        int_id = int_res.json()["id"]
        assert int_res.json()["status"] == "pending"

        # 2. Start authorization flow & capture state
        auth_res = await client.get(
            f"/api/v1/integrations/{int_id}/oauth/authorize",
            headers=headers,
        )
        auth_url = auth_res.json()["authorization_url"]
        state = auth_url.split("state=")[1].split("&")[0]

        # 3. Mock external GitHub token exchange endpoint
        respx_mock.post("https://github.com/login/oauth/access_token").respond(
            200,
            json={
                "access_token": "gho_mock_access_token_999",
                "token_type": "bearer",
                "scope": "read:user,repo",
            },
        )

        # 4. Invoke provider callback
        callback_res = await client.get(
            "/api/v1/integrations/oauth/callback",
            params={"code": "valid_github_auth_code", "state": state},
        )
        assert callback_res.status_code == 200
        assert callback_res.json()["status"] == "connected"

        # 5. Verify integration is now ACTIVE with credential stored
        detail_res = await client.get(f"/api/v1/integrations/{int_id}", headers=headers)
        assert detail_res.status_code == 200
        assert detail_res.json()["status"] == "active"
        assert detail_res.json()["has_credential"] is True

        # 6. Verify single-use state: replaying same state should fail
        replay_res = await client.get(
            "/api/v1/integrations/oauth/callback",
            params={"code": "valid_github_auth_code", "state": state},
        )
        assert replay_res.status_code == 400


class TestTokenAutoRefresh:
    async def test_transparent_token_refresh(self, test_db_session: AsyncSession, respx_mock):
        from app.models.integration import Integration, AuthType, IntegrationStatus
        from app.models.user import User
        from app.core.security import hash_password

        # Create user
        user = User(email="refresh@example.com", password_hash=hash_password("pw"))
        test_db_session.add(user)
        await test_db_session.commit()

        # Create integration
        integration = Integration(
            user_id=user.id,
            service_name="github",
            auth_type=AuthType.OAUTH2,
            status=IntegrationStatus.ACTIVE,
        )
        test_db_session.add(integration)
        await test_db_session.commit()

        # Save expired credential with refresh token
        oauth_service = OAuthService(test_db_session)
        past_expiration = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        await oauth_service.credential_service.save_credential(
            integration_id=integration.id,
            secret_data={
                "access_token": "old_expired_access_token",
                "refresh_token": "valid_refresh_token_777",
                "expires_at": past_expiration,
            },
            expires_at=past_expiration,
        )

        # Mock token refresh endpoint
        respx_mock.post("https://github.com/login/oauth/access_token").respond(
            200,
            json={
                "access_token": "fresh_new_access_token_888",
                "refresh_token": "new_refresh_token_999",
                "expires_in": 3600,
            },
        )

        # Request valid token — should transparently refresh
        valid_token = await oauth_service.get_valid_access_token(integration.id)
        assert valid_token == "fresh_new_access_token_888"

        # Verify credential in DB updated
        creds = await oauth_service.credential_service.get_decrypted_credential(integration.id)
        assert creds["access_token"] == "fresh_new_access_token_888"
        assert creds["refresh_token"] == "new_refresh_token_999"
