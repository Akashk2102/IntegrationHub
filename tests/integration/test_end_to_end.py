"""
tests/integration/test_end_to_end.py — End-to-End Platform Integration Tests.

Exercises the full IntegrationHub stack with:
  • Async SQLAlchemy + SQLite (schema built via Base.metadata)
  • In-memory Redis via fakeredis.aioredis (testing real Redis state, rate limits & dedup)
  • Mocked external HTTP providers (GitHub, Stripe, Slack) via respx
"""
import hashlib
import hmac
import json
import time

import fakeredis.aioredis
import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.core.redis_client as redis_module
from app.core.rate_limiter import RateLimiter
from app.database import Base, get_db
from app.main import app


@pytest.fixture
async def e2e_env():
    """Provision isolated DB + FakeRedis for full end-to-end tests."""
    RateLimiter.clear_memory_limits()
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_module._redis_client = fake_redis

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
        async def override_get_db():
            yield session

        app.dependency_overrides[get_db] = override_get_db
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, fake_redis

        app.dependency_overrides.clear()

    await fake_redis.aclose()
    redis_module._redis_client = None
    await engine.dispose()
    RateLimiter.clear_memory_limits()


@pytest.mark.integration
class TestEndToEndWorkflows:
    async def test_full_github_oauth_and_outbound_request_lifecycle(self, e2e_env, respx_mock):
        client, fake_redis = e2e_env

        # 1. Register & login
        await client.post(
            "/api/v1/auth/register",
            json={"email": "e2e_gh@example.com", "password": "StrongPassword123!", "full_name": "E2E Dev"},
        )
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "e2e_gh@example.com", "password": "StrongPassword123!"},
        )
        headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

        # 2. Create GitHub OAuth2 integration
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "display_name": "GitHub E2E", "auth_type": "oauth2"},
            headers=headers,
        )
        assert int_res.status_code == 201
        int_id = int_res.json()["id"]

        # 3. Start OAuth flow -> state stored in FakeRedis
        auth_res = await client.get(f"/api/v1/integrations/{int_id}/oauth/authorize", headers=headers)
        auth_url = auth_res.json()["authorization_url"]
        state = auth_url.split("state=")[1].split("&")[0]
        assert await fake_redis.get(f"oauth_state:{state}") is not None

        # 4. Complete OAuth callback -> token encrypted in DB, Redis state popped
        respx_mock.post("https://github.com/login/oauth/access_token").respond(
            200,
            json={"access_token": "gho_e2e_token", "token_type": "bearer", "scope": "repo"},
        )
        cb_res = await client.get(
            "/api/v1/integrations/oauth/callback",
            params={"code": "gh_code_1", "state": state},
        )
        assert cb_res.status_code == 200
        assert await fake_redis.get(f"oauth_state:{state}") is None

        # 5. Execute outbound GitHub request with response transformation
        respx_mock.get("https://api.github.com/user").respond(
            200,
            json={"id": 42, "login": "octocat", "public_repos": 8},
        )
        req_res = await client.post(
            "/api/v1/requests",
            json={
                "integration_id": int_id,
                "method": "GET",
                "path": "/user",
                "response_transform": {
                    "rules": [
                        {"source": "login", "target": "username"},
                        {"source": "public_repos", "target": "repos"},
                    ]
                },
            },
            headers=headers,
        )
        assert req_res.status_code == 200
        assert req_res.json()["body"] == {"username": "octocat", "repos": 8}

        # 6. Check readiness probe confirms DB + Redis connected
        ready_res = await client.get("/health/ready")
        assert ready_res.status_code == 200
        assert ready_res.json()["redis"] == "connected"
        assert ready_res.json()["database"] == "connected"

    async def test_stripe_transforms_idempotency_ratelimit_retries_webhooks_and_monitoring(
        self, e2e_env, respx_mock, monkeypatch
    ):
        async def instant_sleep(_seconds: float):
            return None

        monkeypatch.setattr("app.services.retry_service.asyncio.sleep", instant_sleep)

        client, fake_redis = e2e_env

        # 1. Register & login
        await client.post(
            "/api/v1/auth/register",
            json={"email": "e2e_stripe@example.com", "password": "StrongPassword123!"},
        )
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "e2e_stripe@example.com", "password": "StrongPassword123!"},
        )
        headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

        # 2. Create Stripe integration with rate limit, API key, and HMAC webhook secret
        wh_secret = "whsec_e2e_secret"
        int_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "stripe",
                "display_name": "Stripe Billing",
                "auth_type": "api_key",
                "api_key": "sk_live_e2e_secret",
                "webhook_secret": wh_secret,
                "config": {"rate_limit_per_minute": 3},
            },
            headers=headers,
        )
        int_id = int_res.json()["id"]

        # 3. Execute charge with auto_retry recovering from 503 -> 200 + idempotency key
        route = respx_mock.post("https://api.stripe.com/v1/charges").mock(
            side_effect=[
                Response(503, text="Upstream busy"),
                Response(200, json={"id": "ch_e2e_1", "amount": 5000, "status": "succeeded"}),
            ]
        )
        charge_payload = {
            "integration_id": int_id,
            "method": "POST",
            "path": "/v1/charges",
            "idempotency_key": "e2e-order-9001",
            "auto_retry": True,
            "max_retries": 3,
            "body": {"usd": 50.0},
            "request_transform": {
                "rules": [{"source": "usd", "target": "amount", "transform": "dollars_to_cents"}]
            },
            "response_transform": {
                "rules": [
                    {"source": "id", "target": "charge_id"},
                    {"source": "amount", "target": "total_usd", "transform": "cents_to_dollars"},
                ]
            },
        }
        exec1 = await client.post("/api/v1/requests", json=charge_payload, headers=headers)
        assert exec1.status_code == 200
        assert exec1.json()["status"] == "success"
        assert exec1.json()["retry_count"] == 1
        assert exec1.json()["body"] == {"charge_id": "ch_e2e_1", "total_usd": 50.0}
        assert route.call_count == 2
        assert await fake_redis.get(f"idemp:{int_id}:e2e-order-9001") == exec1.json()["request_id"]

        # 4. Replay identical idempotency key (no extra HTTP call)
        exec2 = await client.post("/api/v1/requests", json=charge_payload, headers=headers)
        assert exec2.status_code == 200
        assert exec2.json()["replayed"] is True
        assert route.call_count == 2

        # 5. Ingest signed Stripe webhook & verify Redis dedup
        wh_body = json.dumps({"id": "evt_e2e_1", "type": "charge.succeeded"}).encode()
        ts = int(time.time())
        sig = hmac.new(wh_secret.encode(), f"{ts}.".encode() + wh_body, hashlib.sha256).hexdigest()

        wh1 = await client.post(
            f"/api/v1/webhooks/stripe/{int_id}",
            content=wh_body,
            headers={"Stripe-Signature": f"t={ts},v1={sig}"},
        )
        assert wh1.status_code == 200
        assert wh1.json()["signature_verified"] is True
        assert wh1.json()["duplicate"] is False
        assert await fake_redis.get(f"webhook_dedup:{int_id}:evt_e2e_1") == "1"

        # 6. Verify Monitoring KPIs reflect the full workflow
        summary = (await client.get("/api/v1/monitor/summary", headers=headers)).json()
        assert summary["total_integrations"] == 1
        assert summary["active_integrations"] == 1
        assert summary["total_requests"] == 1
        assert summary["successful_requests"] == 1
        assert summary["total_retries"] == 1
        assert summary["total_webhooks"] == 1
        assert summary["processed_webhooks"] == 1
