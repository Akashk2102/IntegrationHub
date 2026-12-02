"""
tests/unit/test_models.py — Unit tests for SQLAlchemy ORM models and relationships.

Uses SQLite in-memory via aiosqlite for fast, isolated database testing
without requiring an external running PostgreSQL instance.
"""
import json
import pytest
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import select, event

from app.models import (
    Base,
    User,
    Integration,
    Credential,
    IntegrationStatus,
    AuthType,
    ApiRequest,
    RequestStatus,
    WebhookEvent,
    EventStatus,
    RetryLog,
    RetryOutcome,
)
from app.core.security import encrypt_secret, decrypt_secret, hash_password


@pytest.fixture
async def async_db_session():
    """Create a fresh in-memory SQLite database for each test function."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        echo=False,
    )

    # Enable foreign keys for SQLite
    @event.listens_for(engine.sync_engine, "connect")
    def enable_sqlite_foreign_keys(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    # Create all tables from metadata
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


class TestUserModel:
    async def test_create_user(self, async_db_session: AsyncSession):
        user = User(
            email="test@example.com",
            full_name="Test Developer",
            password_hash=hash_password("SuperSecret123!"),
        )
        async_db_session.add(user)
        await async_db_session.commit()

        # Query back
        stmt = select(User).where(User.email == "test@example.com")
        result = await async_db_session.execute(stmt)
        saved_user = result.scalar_one()

        assert saved_user.id is not None
        assert len(saved_user.id) == 36  # UUID length
        assert saved_user.email == "test@example.com"
        assert saved_user.is_active is True
        assert saved_user.is_verified is False
        assert saved_user.created_at is not None
        assert saved_user.updated_at is not None


class TestIntegrationAndCredential:
    async def test_create_integration_with_encrypted_credential(
        self, async_db_session: AsyncSession
    ):
        user = User(
            email="integration_user@example.com",
            password_hash=hash_password("pw"),
        )
        async_db_session.add(user)
        await async_db_session.commit()

        # Create integration
        integration = Integration(
            user_id=user.id,
            service_name="github",
            display_name="GitHub Production",
            auth_type=AuthType.OAUTH2,
            status=IntegrationStatus.ACTIVE,
            config=json.dumps({"base_url": "https://api.github.com"}),
        )
        async_db_session.add(integration)
        await async_db_session.commit()

        # Add encrypted credential
        token_payload = json.dumps({"access_token": "ghp_12345secrettoken"})
        ciphertext = encrypt_secret(token_payload)

        credential = Credential(
            integration_id=integration.id,
            encrypted_value=ciphertext,
            token_type="bearer",
            scope="repo,read:user",
        )
        async_db_session.add(credential)
        await async_db_session.commit()

        # Query back and verify decryption
        stmt = select(Integration).where(Integration.id == integration.id)
        result = await async_db_session.execute(stmt)
        saved_integration = result.scalar_one()

        assert saved_integration.credential is not None
        assert saved_integration.credential.token_type == "bearer"

        decrypted_json = decrypt_secret(saved_integration.credential.encrypted_value)
        data = json.loads(decrypted_json)
        assert data["access_token"] == "ghp_12345secrettoken"

    async def test_user_cascade_delete(self, async_db_session: AsyncSession):
        """Deleting a user must delete associated integrations and credentials."""
        user = User(
            email="delete_me@example.com",
            password_hash=hash_password("pw"),
        )
        async_db_session.add(user)
        await async_db_session.commit()

        integration = Integration(
            user_id=user.id,
            service_name="slack",
            auth_type=AuthType.API_KEY,
        )
        async_db_session.add(integration)
        await async_db_session.commit()

        cred = Credential(
            integration_id=integration.id,
            encrypted_value=encrypt_secret("xoxb-dummy-slack-token"),
        )
        async_db_session.add(cred)
        await async_db_session.commit()

        # Delete user
        await async_db_session.delete(user)
        await async_db_session.commit()

        # Verify integration and credential are gone
        int_stmt = select(Integration).where(Integration.id == integration.id)
        res_int = await async_db_session.execute(int_stmt)
        assert res_int.scalar_one_or_none() is None

        cred_stmt = select(Credential).where(Credential.id == cred.id)
        res_cred = await async_db_session.execute(cred_stmt)
        assert res_cred.scalar_one_or_none() is None


class TestApiRequestAndRetryLog:
    async def test_api_request_with_retry_logs(self, async_db_session: AsyncSession):
        user = User(
            email="api_test@example.com",
            password_hash=hash_password("pw"),
        )
        async_db_session.add(user)
        await async_db_session.commit()

        integration = Integration(
            user_id=user.id,
            service_name="stripe",
            auth_type=AuthType.API_KEY,
        )
        async_db_session.add(integration)
        await async_db_session.commit()

        req = ApiRequest(
            integration_id=integration.id,
            idempotency_key="req_unique_123",
            method="POST",
            url="https://api.stripe.com/v1/charges",
            request_body='{"amount": 2000}',
            status=RequestStatus.SUCCESS,
            response_status_code=200,
            duration_ms=250,
            retry_count=1,
        )
        async_db_session.add(req)
        await async_db_session.commit()

        retry_1 = RetryLog(
            api_request_id=req.id,
            attempt_number=1,
            response_status_code=503,
            delay_before_ms=0,
            duration_ms=100,
            outcome=RetryOutcome.FAILED,
            error_message="Service Unavailable",
        )
        retry_2 = RetryLog(
            api_request_id=req.id,
            attempt_number=2,
            response_status_code=200,
            delay_before_ms=1000,
            duration_ms=150,
            outcome=RetryOutcome.SUCCESS,
        )
        async_db_session.add_all([retry_1, retry_2])
        await async_db_session.commit()

        # Query back
        stmt = select(ApiRequest).where(ApiRequest.id == req.id)
        result = await async_db_session.execute(stmt)
        saved_req = result.scalar_one()

        assert saved_req.status == RequestStatus.SUCCESS
        assert len(saved_req.retry_logs) == 2
        assert saved_req.retry_logs[0].response_status_code == 503
        assert saved_req.retry_logs[1].outcome == RetryOutcome.SUCCESS


class TestWebhookEventModel:
    async def test_create_webhook_event(self, async_db_session: AsyncSession):
        user = User(
            email="webhook_user@example.com",
            password_hash=hash_password("pw"),
        )
        async_db_session.add(user)
        await async_db_session.commit()

        integration = Integration(
            user_id=user.id,
            service_name="github",
            auth_type=AuthType.OAUTH2,
        )
        async_db_session.add(integration)
        await async_db_session.commit()

        event = WebhookEvent(
            integration_id=integration.id,
            service_name="github",
            external_event_id="gh_deliv_987654321",
            event_type="push",
            raw_payload='{"ref": "refs/heads/main"}',
            signature_verified=True,
            status=EventStatus.RECEIVED,
        )
        async_db_session.add(event)
        await async_db_session.commit()

        stmt = select(WebhookEvent).where(WebhookEvent.external_event_id == "gh_deliv_987654321")
        result = await async_db_session.execute(stmt)
        saved_event = result.scalar_one()

        assert saved_event.signature_verified is True
        assert saved_event.status == EventStatus.RECEIVED
        assert saved_event.event_type == "push"
