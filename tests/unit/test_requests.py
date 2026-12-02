"""
tests/unit/test_requests.py — Unit & Integration tests for Outbound API Request Execution.

Tests cover:
• Request execution with dynamic credential injection
• Complete audit logging to database with header redaction
• External error & HTTP failure handling
• Timeout benchmarking
• Multi-tenant user isolation for request logs
"""
import pytest
from httpx import ASGITransport, AsyncClient, TimeoutException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy import event

from app.database import Base, get_db
from app.main import app


@pytest.fixture
async def test_db_session():
    """Create an isolated in-memory SQLite database for request execution tests."""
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
    async def override_get_db():
        yield test_db_session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def get_auth_headers(client: AsyncClient, email: str = "req_user@example.com") -> dict[str, str]:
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


class TestRequestExecution:
    async def test_execute_request_success(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "exec_success@example.com")

        # 1. Create active Stripe integration
        int_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "stripe",
                "auth_type": "api_key",
                "api_key": "sk_test_mock_12345",
            },
            headers=headers,
        )
        int_id = int_res.json()["id"]

        # 2. Mock Stripe customers endpoint
        route = respx_mock.post("https://api.stripe.com/v1/customers").respond(
            200,
            json={"id": "cus_12345", "object": "customer", "email": "alice@corp.com"},
            headers={"Content-Type": "application/json"},
        )

        # 3. Execute request through IntegrationHub
        exec_payload = {
            "integration_id": int_id,
            "method": "POST",
            "path": "/v1/customers",
            "body": {"email": "alice@corp.com"},
        }
        res = await client.post("/api/v1/requests", json=exec_payload, headers=headers)
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "success"
        assert data["status_code"] == 200
        assert data["body"]["id"] == "cus_12345"
        assert data["duration_ms"] >= 0
        assert "request_id" in data

        # Verify credential was injected by the connector into outbound call
        assert route.called
        last_request = route.calls.last.request
        assert last_request.headers["authorization"] == "Bearer sk_test_mock_12345"

    async def test_audit_log_redaction_and_persistence(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "audit_user@example.com")

        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_test_999"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        respx_mock.get("https://api.stripe.com/v1/balance").respond(
            200, json={"available": [{"amount": 5000}]}
        )

        exec_res = await client.post(
            "/api/v1/requests",
            json={"integration_id": int_id, "method": "GET", "path": "/v1/balance"},
            headers=headers,
        )
        req_id = exec_res.json()["request_id"]

        # Fetch detail audit log
        detail_res = await client.get(f"/api/v1/requests/{req_id}", headers=headers)
        assert detail_res.status_code == 200
        detail = detail_res.json()
        assert detail["id"] == req_id
        assert detail["status"] == "success"
        assert detail["response_status_code"] == 200
        assert detail["request_headers"]["Authorization"] == "[REDACTED]"
        assert "sk_test_999" not in str(detail["request_headers"])
        assert detail["response_body"]["available"][0]["amount"] == 5000

    async def test_execute_request_external_failure(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "fail_user@example.com")

        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_test_bad"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        respx_mock.get("https://api.stripe.com/v1/bad").respond(
            401, json={"error": {"message": "Invalid API Key"}}
        )

        exec_res = await client.post(
            "/api/v1/requests",
            json={"integration_id": int_id, "method": "GET", "path": "/v1/bad"},
            headers=headers,
        )
        assert exec_res.status_code == 200
        data = exec_res.json()
        assert data["status"] == "failed"
        assert data["status_code"] == 401
        assert "Invalid API Key" in str(data["body"])

    async def test_execute_request_timeout(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "timeout_user@example.com")

        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_test_123"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        # Simulate timeout
        respx_mock.get("https://api.stripe.com/v1/slow").mock(
            side_effect=TimeoutException("Simulated gateway timeout")
        )

        exec_res = await client.post(
            "/api/v1/requests",
            json={"integration_id": int_id, "method": "GET", "path": "/v1/slow"},
            headers=headers,
        )
        assert exec_res.status_code == 200
        data = exec_res.json()
        assert data["status"] == "failed"
        assert data["status_code"] == 504
        assert "timed out" in str(data["body"]).lower()

    async def test_execute_request_inactive_integration(self, client: AsyncClient):
        headers = await get_auth_headers(client, "inactive_user@example.com")

        # Integration in pending state (no credentials attached)
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        exec_res = await client.post(
            "/api/v1/requests",
            json={"integration_id": int_id, "method": "GET", "path": "/user"},
            headers=headers,
        )
        assert exec_res.status_code == 422
        assert "pending" in exec_res.json()["detail"].lower()


class TestRequestHistoryIsolation:
    async def test_request_history_tenant_isolation(self, client: AsyncClient, respx_mock):
        headers_a = await get_auth_headers(client, "user_a_hist@example.com")
        headers_b = await get_auth_headers(client, "user_b_hist@example.com")

        int_a = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_a"},
            headers=headers_a,
        )
        int_a_id = int_a.json()["id"]

        respx_mock.get("https://api.stripe.com/v1/test").respond(200, json={"ok": True})

        req_a = await client.post(
            "/api/v1/requests",
            json={"integration_id": int_a_id, "method": "GET", "path": "/v1/test"},
            headers=headers_a,
        )
        req_a_id = req_a.json()["request_id"]

        # User B should not see User A's request in history
        list_b = await client.get("/api/v1/requests", headers=headers_b)
        assert list_b.status_code == 200
        assert len(list_b.json()) == 0

        # User B should receive 404 when querying detail directly
        detail_b = await client.get(f"/api/v1/requests/{req_a_id}", headers=headers_b)
        assert detail_b.status_code == 404
