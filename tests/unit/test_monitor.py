"""
tests/unit/test_monitor.py — Unit & integration tests for Monitoring & Structured Logging.

Tests cover:
• X-Request-ID correlation header generation and pass-through
• X-Process-Time-Ms response header
• Sensitive key redaction in structlog processor
• Health (/health) and readiness (/health/ready) probes
• Monitor summary KPIs (integrations, requests, success rate, retries, webhooks)
• Per-integration health breakdown & multi-tenant isolation
• Request status-code histogram & recent failure listing
"""
import json
import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.logging import _redact_sensitive
from app.database import Base, get_db
from app.main import app


@pytest.fixture
async def test_db_session():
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


async def get_auth_headers(client: AsyncClient, email: str = "mon_user@example.com") -> dict[str, str]:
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


class TestMiddlewareAndLogging:
    async def test_request_id_and_timing_headers(self, client: AsyncClient):
        # Auto-generated correlation ID
        r1 = await client.get("/health")
        assert r1.status_code == 200
        assert "X-Request-ID" in r1.headers
        assert len(r1.headers["X-Request-ID"]) == 36
        assert "X-Process-Time-Ms" in r1.headers

        # Client-supplied correlation ID preserved
        r2 = await client.get("/health", headers={"X-Request-ID": "trace-abc-999"})
        assert r2.headers["X-Request-ID"] == "trace-abc-999"

    async def test_readiness_probe(self, client: AsyncClient):
        res = await client.get("/health/ready")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "ready"
        assert data["database"] == "connected"

    def test_structlog_redacts_sensitive_keys(self):
        event_dict = {
            "event": "auth_attempt",
            "user_id": "u-1",
            "api_key": "sk_live_secret",
            "access_token": "gho_secret",
            "password": "hunter2",
            "Authorization": "Bearer abc",
        }
        cleaned = _redact_sensitive(None, "info", event_dict)
        assert cleaned["user_id"] == "u-1"
        assert cleaned["api_key"] == "[REDACTED]"
        assert cleaned["access_token"] == "[REDACTED]"
        assert cleaned["password"] == "[REDACTED]"
        assert cleaned["Authorization"] == "[REDACTED]"


class TestMonitoringEndpoints:
    async def test_monitor_summary_integrations_and_stats(
        self, client: AsyncClient, respx_mock, monkeypatch
    ):
        async def instant_sleep(_seconds: float):
            return None

        monkeypatch.setattr("app.services.retry_service.asyncio.sleep", instant_sleep)

        headers = await get_auth_headers(client, "metrics@example.com")
        other_headers = await get_auth_headers(client, "other_metrics@example.com")

        # Create 2 integrations for primary user (1 active, 1 pending) + 1 for other user
        stripe_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "stripe", "auth_type": "api_key", "api_key": "sk_mon"},
            headers=headers,
        )
        stripe_id = stripe_res.json()["id"]

        await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers,
        )

        # Other user's integration must NOT pollute primary user's metrics
        await client.post(
            "/api/v1/integrations",
            json={"service_name": "slack", "auth_type": "api_key", "api_key": "xoxb-other"},
            headers=other_headers,
        )

        # Mock 1 immediate 200, 1 permanent 401 failure, 1 auto-retried (503 -> 200)
        respx_mock.get("https://api.stripe.com/v1/balance").respond(200, json={"ok": True})
        respx_mock.get("https://api.stripe.com/v1/bad").respond(401, json={"error": "bad key"})
        respx_mock.get("https://api.stripe.com/v1/flaky").mock(
            side_effect=[Response(503, text="busy"), Response(200, json={"ok": True})]
        )

        await client.post(
            "/api/v1/requests",
            json={"integration_id": stripe_id, "method": "GET", "path": "/v1/balance"},
            headers=headers,
        )
        await client.post(
            "/api/v1/requests",
            json={"integration_id": stripe_id, "method": "GET", "path": "/v1/bad"},
            headers=headers,
        )
        await client.post(
            "/api/v1/requests",
            json={
                "integration_id": stripe_id,
                "method": "GET",
                "path": "/v1/flaky",
                "auto_retry": True,
                "max_retries": 3,
            },
            headers=headers,
        )

        # Ingest 1 webhook on Stripe integration
        await client.post(
            f"/api/v1/webhooks/stripe/{stripe_id}",
            content=json.dumps({"id": "evt_mon_1", "type": "charge.succeeded"}).encode(),
        )

        # 1. Summary endpoint
        sum_res = await client.get("/api/v1/monitor/summary", headers=headers)
        assert sum_res.status_code == 200
        summary = sum_res.json()
        assert summary["total_integrations"] == 2
        assert summary["active_integrations"] == 1
        assert summary["pending_integrations"] == 1
        assert summary["total_requests"] == 3
        assert summary["successful_requests"] == 2
        assert summary["failed_requests"] == 1
        assert summary["total_retries"] == 1
        assert summary["success_rate_pct"] == pytest.approx(66.67, rel=0.05)
        assert summary["total_webhooks"] == 1
        assert summary["processed_webhooks"] == 1

        # 2. Per-integration health
        health_res = await client.get("/api/v1/monitor/integrations", headers=headers)
        assert health_res.status_code == 200
        health_items = health_res.json()
        assert len(health_items) == 2
        stripe_health = next(h for h in health_items if h["id"] == stripe_id)
        assert stripe_health["total_requests"] == 3
        assert stripe_health["failed_requests"] == 1
        assert stripe_health["total_webhooks"] == 1

        # 3. Request stats & failure breakdown
        stats_res = await client.get("/api/v1/monitor/requests/stats", headers=headers)
        assert stats_res.status_code == 200
        stats = stats_res.json()
        assert stats["total_requests"] == 3
        assert stats["total_retry_attempts"] == 2  # flaky logged 2 attempts
        codes = {item["status_code"]: item["count"] for item in stats["status_code_breakdown"]}
        assert codes[200] == 2
        assert codes[401] == 1
        assert len(stats["recent_failures"]) == 1
        assert stats["recent_failures"][0]["response_status_code"] == 401
        assert stats["recent_failures"][0]["service_name"] == "stripe"
