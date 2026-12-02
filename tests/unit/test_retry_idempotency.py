"""
tests/unit/test_retry_idempotency.py — Unit & integration tests for Retry, Rate Limiting & Idempotency.

Tests cover:
• Exponential backoff & Retry-After header calculation
• Per-integration rate limiting (429 enforcement)
• Outbound idempotency key replay (replayed=True) & conflict detection (409)
• Automatic transient retries (503/429 -> 200) & non-retryable 4xx short-circuiting
• Exhausted retries transitioning to DEAD state
• Manual retry endpoint (POST /requests/{id}/retry) & retry log audit trail
"""
import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.rate_limiter import RateLimiter
from app.database import Base, get_db
from app.main import app
from app.services.retry_service import compute_backoff_ms, is_retryable_status


@pytest.fixture
async def test_db_session():
    RateLimiter.clear_memory_limits()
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
    RateLimiter.clear_memory_limits()


@pytest.fixture
async def client(test_db_session: AsyncSession):
    async def override_get_db():
        yield test_db_session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def get_auth_headers(client: AsyncClient, email: str = "retry_user@example.com") -> dict[str, str]:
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


class TestBackoffAndClassification:
    def test_exponential_backoff_without_jitter(self):
        assert compute_backoff_ms(1, base_delay_seconds=1.0, max_delay_seconds=30.0, jitter=False) == 1000
        assert compute_backoff_ms(2, base_delay_seconds=1.0, max_delay_seconds=30.0, jitter=False) == 2000
        assert compute_backoff_ms(3, base_delay_seconds=1.0, max_delay_seconds=30.0, jitter=False) == 4000
        assert compute_backoff_ms(6, base_delay_seconds=1.0, max_delay_seconds=10.0, jitter=False) == 10000

    def test_retry_after_header_honored_and_capped(self):
        assert compute_backoff_ms(1, max_delay_seconds=60.0, retry_after_header="5") == 5000
        assert compute_backoff_ms(1, max_delay_seconds=10.0, retry_after_header="999") == 10000

    def test_retryable_status_classification(self):
        for code in (429, 500, 502, 503, 504):
            assert is_retryable_status(code) is True
        for code in (200, 400, 401, 403, 404, 422):
            assert is_retryable_status(code) is False


class TestIdempotencyAndRateLimiting:
    async def test_idempotency_key_replay_and_conflict(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "idemp@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_idemp"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        route = respx_mock.post("https://api.stripe.com/v1/charges").respond(
            200, json={"id": "ch_idemp_1", "amount": 1000}
        )

        payload = {
            "integration_id": int_id,
            "method": "POST",
            "path": "/v1/charges",
            "body": {"amount": 1000},
            "idempotency_key": "charge-abc-123",
        }
        r1 = await client.post("/api/v1/requests", json=payload, headers=headers)
        assert r1.status_code == 200
        assert r1.json()["replayed"] is False
        assert r1.json()["body"]["id"] == "ch_idemp_1"

        # Second call with identical key + body -> replayed from DB without calling Stripe
        r2 = await client.post("/api/v1/requests", json=payload, headers=headers)
        assert r2.status_code == 200
        assert r2.json()["replayed"] is True
        assert r2.json()["request_id"] == r1.json()["request_id"]
        assert r2.json()["body"]["id"] == "ch_idemp_1"
        assert route.call_count == 1

        # Reusing same key with DIFFERENT body -> 409 Conflict
        conflict_payload = {**payload, "body": {"amount": 9999}}
        r3 = await client.post("/api/v1/requests", json=conflict_payload, headers=headers)
        assert r3.status_code == 409

    async def test_rate_limiter_enforced_per_integration(self, client: AsyncClient, respx_mock):
        headers = await get_auth_headers(client, "ratelimit@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "stripe",
                "auth_type": "api_key",
                "api_key": "sk_rl",
                "config": {"rate_limit_per_minute": 2},
            },
            headers=headers,
        )
        int_id = int_res.json()["id"]

        respx_mock.get("https://api.stripe.com/v1/balance").respond(200, json={"ok": True})

        for _ in range(2):
            ok = await client.post(
                "/api/v1/requests",
                json={"integration_id": int_id, "method": "GET", "path": "/v1/balance"},
                headers=headers,
            )
            assert ok.status_code == 200

        # 3rd request within window must be blocked with 429
        blocked = await client.post(
            "/api/v1/requests",
            json={"integration_id": int_id, "method": "GET", "path": "/v1/balance"},
            headers=headers,
        )
        assert blocked.status_code == 429
        assert "rate limit" in blocked.json()["detail"].lower()


class TestAutomaticAndManualRetries:
    async def test_auto_retry_recovers_from_transient_503(
        self, client: AsyncClient, respx_mock, monkeypatch
    ):
        # Skip real asyncio.sleep delays in unit tests
        async def instant_sleep(_seconds: float):
            return None

        monkeypatch.setattr("app.services.retry_service.asyncio.sleep", instant_sleep)

        headers = await get_auth_headers(client, "autoretry@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_retry"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        route = respx_mock.get("https://api.stripe.com/v1/flaky").mock(
            side_effect=[
                Response(503, text="Service Unavailable"),
                Response(429, headers={"Retry-After": "1"}, text="Too Many Requests"),
                Response(200, json={"recovered": True}),
            ]
        )

        res = await client.post(
            "/api/v1/requests",
            json={
                "integration_id": int_id,
                "method": "GET",
                "path": "/v1/flaky",
                "auto_retry": True,
                "max_retries": 4,
            },
            headers=headers,
        )
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "success"
        assert data["retry_count"] == 2
        assert data["body"] == {"recovered": True}
        assert route.call_count == 3

        # Inspect RetryLog audit history
        logs_res = await client.get(
            f"/api/v1/requests/{data['request_id']}/retries", headers=headers
        )
        assert logs_res.status_code == 200
        logs = logs_res.json()
        assert len(logs) == 3
        assert [item["response_status_code"] for item in logs] == [503, 429, 200]
        assert [item["outcome"] for item in logs] == ["failed", "failed", "success"]
        assert logs[2]["delay_before_ms"] == 1000  # honored Retry-After: 1

    async def test_auto_retry_exhaustion_marks_dead(
        self, client: AsyncClient, respx_mock, monkeypatch
    ):
        async def instant_sleep(_seconds: float):
            return None

        monkeypatch.setattr("app.services.retry_service.asyncio.sleep", instant_sleep)

        headers = await get_auth_headers(client, "dead_user@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_dead"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        respx_mock.get("https://api.stripe.com/v1/down").respond(502, text="Bad Gateway")

        res = await client.post(
            "/api/v1/requests",
            json={
                "integration_id": int_id,
                "method": "GET",
                "path": "/v1/down",
                "auto_retry": True,
                "max_retries": 3,
            },
            headers=headers,
        )
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "dead"
        assert data["retry_count"] == 2

        logs_res = await client.get(
            f"/api/v1/requests/{data['request_id']}/retries", headers=headers
        )
        logs = logs_res.json()
        assert len(logs) == 3
        assert logs[-1]["outcome"] == "dead"

    async def test_non_retryable_4xx_stops_immediately(
        self, client: AsyncClient, respx_mock
    ):
        headers = await get_auth_headers(client, "4xx@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_4xx"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        route = respx_mock.post("https://api.stripe.com/v1/charges").respond(
            400, json={"error": "invalid_request"}
        )

        res = await client.post(
            "/api/v1/requests",
            json={
                "integration_id": int_id,
                "method": "POST",
                "path": "/v1/charges",
                "body": {"bad": True},
                "auto_retry": True,
                "max_retries": 5,
            },
            headers=headers,
        )
        assert res.status_code == 200
        assert res.json()["status"] == "failed"
        assert route.call_count == 1  # must NOT retry 400 Bad Request

    async def test_manual_retry_endpoint_recovers_failed_request(
        self, client: AsyncClient, respx_mock
    ):
        headers = await get_auth_headers(client, "manual_retry@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_manual"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        respx_mock.get("https://api.stripe.com/v1/orders").mock(
            side_effect=[
                Response(503, text="Temporary outage"),
                Response(200, json={"orders": [1, 2, 3]}),
            ]
        )

        # Initial call fails
        first = await client.post(
            "/api/v1/requests",
            json={"integration_id": int_id, "method": "GET", "path": "/v1/orders"},
            headers=headers,
        )
        req_id = first.json()["request_id"]
        assert first.json()["status"] == "failed"

        # Manual retry succeeds
        retried = await client.post(
            f"/api/v1/requests/{req_id}/retry", headers=headers
        )
        assert retried.status_code == 200
        assert retried.json()["status"] == "success"
        assert retried.json()["retry_count"] == 1
        assert retried.json()["body"] == {"orders": [1, 2, 3]}

        # Retrying an already succeeded request should return 422
        again = await client.post(
            f"/api/v1/requests/{req_id}/retry", headers=headers
        )
        assert again.status_code == 422
