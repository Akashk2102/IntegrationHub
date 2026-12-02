"""
tests/unit/test_integrations.py — Unit & Integration tests for Integration Configuration.

Tests cover:
• Service discovery registry
• Integration creation (OAuth2 pending vs API key active)
• Credential encryption verification (no plaintext leaked in responses)
• Multi-tenant user isolation (User A cannot access User B's integrations)
• Updating and cascading deletion
• Connection test probe with mocked external responses
"""
import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy import event

from app.database import Base, get_db
from app.main import app


@pytest.fixture
async def test_db_session():
    """Create an isolated in-memory SQLite database for integration tests."""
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
    """Provide an AsyncClient configured to use the test database session."""
    async def override_get_db():
        yield test_db_session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def get_auth_headers(client: AsyncClient, email: str = "test@example.com") -> dict[str, str]:
    """Helper to register, login, and obtain authorization headers."""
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


class TestServiceDiscovery:
    async def test_list_supported_services(self, client: AsyncClient):
        response = await client.get("/api/v1/integrations/services")
        assert response.status_code == 200
        services = response.json()
        service_names = [s["service_name"] for s in services]
        assert "github" in service_names
        assert "stripe" in service_names
        assert "slack" in service_names


class TestIntegrationLifecycle:
    async def test_create_integration_with_api_key(self, client: AsyncClient):
        headers = await get_auth_headers(client, "stripe_user@example.com")
        payload = {
            "service_name": "stripe",
            "display_name": "Stripe Production",
            "auth_type": "api_key",
            "config": {"base_url": "https://api.stripe.com"},
            "api_key": "sk_test_supersecret12345",
        }
        res = await client.post("/api/v1/integrations", json=payload, headers=headers)
        assert res.status_code == 201
        data = res.json()
        assert data["service_name"] == "stripe"
        assert data["display_name"] == "Stripe Production"
        assert data["auth_type"] == "api_key"
        assert data["status"] == "active"
        assert data["has_credential"] is True
        # Verify secret was not leaked
        assert "api_key" not in data
        assert "sk_test" not in str(data)

    async def test_create_integration_unsupported_auth_type(self, client: AsyncClient):
        headers = await get_auth_headers(client, "bad_auth@example.com")
        payload = {
            "service_name": "stripe",
            "auth_type": "basic",  # Stripe only supports api_key
        }
        res = await client.post("/api/v1/integrations", json=payload, headers=headers)
        assert res.status_code == 422
        assert "not supported" in res.json()["detail"].lower()

    async def test_list_user_integrations(self, client: AsyncClient):
        headers = await get_auth_headers(client, "multi@example.com")

        # Create two integrations
        await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers,
        )
        await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_123"},
            headers=headers,
        )

        res = await client.get("/api/v1/integrations", headers=headers)
        assert res.status_code == 200
        items = res.json()
        assert len(items) == 2

    async def test_update_and_delete_integration(self, client: AsyncClient):
        headers = await get_auth_headers(client, "update_test@example.com")
        create_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2", "display_name": "Old Name"},
            headers=headers,
        )
        int_id = create_res.json()["id"]

        # Update
        patch_res = await client.patch(
            f"/api/v1/integrations/{int_id}",
            json={"display_name": "New Name"},
            headers=headers,
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["display_name"] == "New Name"

        # Delete
        del_res = await client.delete(f"/api/v1/integrations/{int_id}", headers=headers)
        assert del_res.status_code == 204

        # Verify not found
        get_res = await client.get(f"/api/v1/integrations/{int_id}", headers=headers)
        assert get_res.status_code == 404


class TestUserIsolation:
    async def test_cross_user_isolation(self, client: AsyncClient):
        """User B must not be able to view, update, or delete User A's integration."""
        headers_a = await get_auth_headers(client, "user_a@example.com")
        headers_b = await get_auth_headers(client, "user_b@example.com")

        # User A creates integration
        res_a = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers_a,
        )
        int_a_id = res_a.json()["id"]

        # User B attempts to access it
        get_b = await client.get(f"/api/v1/integrations/{int_a_id}", headers=headers_b)
        assert get_b.status_code == 404

        del_b = await client.delete(f"/api/v1/integrations/{int_a_id}", headers=headers_b)
        assert del_b.status_code == 404


class TestConnectionProbe:
    async def test_connection_test_success(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "probe_user@example.com")

        # Create integration with API key
        create_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "github",
                "auth_type": "api_key",
                "api_key": "ghp_mock_token_12345",
            },
            headers=headers,
        )
        int_id = create_res.json()["id"]

        # Mock GitHub /user endpoint
        respx_mock.get("https://api.github.com/user").mock(
            return_value=Response(200, json={"login": "octocat"})
        )

        # Call test endpoint
        test_res = await client.post(f"/api/v1/integrations/{int_id}/test", headers=headers)
        assert test_res.status_code == 200
        result = test_res.json()
        assert result["success"] is True
        assert "octocat" in result["message"]
        assert result["status"] == "active"

    async def test_connection_test_failure(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "probe_fail@example.com")

        create_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "github",
                "auth_type": "api_key",
                "api_key": "ghp_invalid_token",
            },
            headers=headers,
        )
        int_id = create_res.json()["id"]

        # Mock GitHub 401 Unauthorized
        respx_mock.get("https://api.github.com/user").mock(
            return_value=Response(401, text="Bad credentials")
        )

        test_res = await client.post(f"/api/v1/integrations/{int_id}/test", headers=headers)
        assert test_res.status_code == 200
        result = test_res.json()
        assert result["success"] is False
        assert result["status"] == "error"
