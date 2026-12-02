"""
tests/unit/test_webhooks.py — Unit & integration tests for Webhook Handling.

Tests cover:
• GitHub, Stripe, and Slack HMAC-SHA256 signature verification & replay protection
• Rejection of tampered payloads / invalid signatures (401)
• Idempotent deduplication of repeated deliveries (200 with duplicate=True)
• Encrypted webhook_secret storage without plaintext leakage
• Tenant-isolated webhook event history & detail retrieval
"""
import hashlib
import hmac
import json
import time

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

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


async def get_auth_headers(client: AsyncClient, email: str = "wh_user@example.com") -> dict[str, str]:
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


class TestWebhookSignatures:
    async def test_github_webhook_valid_and_tampered_signature(self, client: AsyncClient):
        headers = await get_auth_headers(client, "gh_wh@example.com")
        secret = "gh_wh_secret_12345"

        int_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "github",
                "auth_type": "api_key",
                "api_key": "ghp_mock",
                "webhook_secret": secret,
            },
            headers=headers,
        )
        assert int_res.status_code == 201
        int_data = int_res.json()
        assert int_data["has_webhook_secret"] is True
        assert secret not in json.dumps(int_data)
        int_id = int_data["id"]

        payload = {"action": "opened", "number": 42}
        raw_body = json.dumps(payload).encode("utf-8")
        sig = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()

        # Valid signature
        res = await client.post(
            f"/api/v1/webhooks/github/{int_id}",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": sig,
                "X-GitHub-Delivery": "deliv-1001",
                "X-GitHub-Event": "pull_request",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "processed"
        assert body["signature_verified"] is True
        assert body["external_event_id"] == "deliv-1001"
        assert body["event_type"] == "pull_request.opened"
        assert body["duplicate"] is False

        # Tampered payload with original signature -> 401
        tampered_body = json.dumps({"action": "opened", "number": 999}).encode("utf-8")
        bad_res = await client.post(
            f"/api/v1/webhooks/github/{int_id}",
            content=tampered_body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": sig,
                "X-GitHub-Delivery": "deliv-1002",
            },
        )
        assert bad_res.status_code == 401

    async def test_stripe_webhook_signature_and_replay_protection(self, client: AsyncClient):
        headers = await get_auth_headers(client, "stripe_wh@example.com")
        secret = "whsec_stripe_test_secret"

        int_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "stripe",
                "auth_type": "api_key",
                "api_key": "sk_test",
                "webhook_secret": secret,
            },
            headers=headers,
        )
        int_id = int_res.json()["id"]

        payload = {"id": "evt_12345", "type": "payment_intent.succeeded", "data": {"amount": 2000}}
        raw_body = json.dumps(payload).encode("utf-8")

        # Valid current timestamp
        now_ts = int(time.time())
        signed_payload = f"{now_ts}.".encode("utf-8") + raw_body
        sig = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()

        res = await client.post(
            f"/api/v1/webhooks/stripe/{int_id}",
            content=raw_body,
            headers={"Stripe-Signature": f"t={now_ts},v1={sig}"},
        )
        assert res.status_code == 200
        assert res.json()["signature_verified"] is True
        assert res.json()["event_type"] == "payment_intent.succeeded"

        # Stale timestamp (> 5 min ago) -> 401 replay protection
        old_ts = now_ts - 600
        old_signed = f"{old_ts}.".encode("utf-8") + raw_body
        old_sig = hmac.new(secret.encode(), old_signed, hashlib.sha256).hexdigest()
        replay_res = await client.post(
            f"/api/v1/webhooks/stripe/{int_id}",
            content=raw_body,
            headers={"Stripe-Signature": f"t={old_ts},v1={old_sig}"},
        )
        assert replay_res.status_code == 401

    async def test_slack_webhook_signature(self, client: AsyncClient):
        headers = await get_auth_headers(client, "slack_wh@example.com")
        secret = "slack_signing_secret_xyz"

        int_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "slack",
                "auth_type": "api_key",
                "api_key": "xoxb-test",
                "webhook_secret": secret,
            },
            headers=headers,
        )
        int_id = int_res.json()["id"]

        payload = {"event_id": "Ev999", "type": "event_callback", "event": {"type": "app_mention"}}
        raw_body = json.dumps(payload).encode("utf-8")
        ts = str(int(time.time()))
        basestring = f"v0:{ts}:".encode("utf-8") + raw_body
        sig = "v0=" + hmac.new(secret.encode(), basestring, hashlib.sha256).hexdigest()

        res = await client.post(
            f"/api/v1/webhooks/slack/{int_id}",
            content=raw_body,
            headers={
                "X-Slack-Request-Timestamp": ts,
                "X-Slack-Signature": sig,
            },
        )
        assert res.status_code == 200
        assert res.json()["signature_verified"] is True
        assert res.json()["event_type"] == "app_mention"
        assert res.json()["external_event_id"] == "Ev999"


class TestWebhookDeduplicationAndHistory:
    async def test_duplicate_webhook_is_idempotent(self, client: AsyncClient):
        headers = await get_auth_headers(client, "dedup_wh@example.com")
        int_res = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers,
        )
        int_id = int_res.json()["id"]

        raw_body = json.dumps({"ref": "refs/heads/main"}).encode("utf-8")
        wh_headers = {"X-GitHub-Delivery": "deliv-dup-1", "X-GitHub-Event": "push"}

        first = await client.post(f"/api/v1/webhooks/github/{int_id}", content=raw_body, headers=wh_headers)
        assert first.status_code == 200
        assert first.json()["duplicate"] is False
        assert first.json()["signature_verified"] is False

        # Re-deliver same external_event_id
        second = await client.post(f"/api/v1/webhooks/github/{int_id}", content=raw_body, headers=wh_headers)
        assert second.status_code == 200
        assert second.json()["duplicate"] is True
        assert second.json()["status"] == "duplicate"
        assert second.json()["event_id"] == first.json()["event_id"]

        # Only 1 event should exist in history
        events_res = await client.get("/api/v1/webhooks/events", headers=headers)
        assert events_res.status_code == 200
        assert len(events_res.json()) == 1

    async def test_webhook_history_tenant_isolation(self, client: AsyncClient):
        headers_a = await get_auth_headers(client, "wh_a@example.com")
        headers_b = await get_auth_headers(client, "wh_b@example.com")

        int_a = await client.post(
            "/api/v1/integrations",
            json={"service_name": "github", "auth_type": "oauth2"},
            headers=headers_a,
        )
        int_a_id = int_a.json()["id"]

        ingest = await client.post(
            f"/api/v1/webhooks/github/{int_a_id}",
            content=json.dumps({"hello": "world"}).encode("utf-8"),
            headers={"X-GitHub-Delivery": "deliv-iso-1", "X-GitHub-Event": "ping"},
        )
        event_id = ingest.json()["event_id"]

        # Owner A can inspect detail
        detail_a = await client.get(f"/api/v1/webhooks/events/{event_id}", headers=headers_a)
        assert detail_a.status_code == 200
        assert detail_a.json()["raw_payload"] == {"hello": "world"}

        # User B sees empty list and 404 on detail
        list_b = await client.get("/api/v1/webhooks/events", headers=headers_b)
        assert list_b.status_code == 200
        assert len(list_b.json()) == 0

        detail_b = await client.get(f"/api/v1/webhooks/events/{event_id}", headers=headers_b)
        assert detail_b.status_code == 404
