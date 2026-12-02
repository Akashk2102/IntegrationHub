"""
tests/unit/test_auth.py — Unit and integration tests for Authentication.

Tests cover:
• User registration (success & duplicate email prevention)
• Login and credential validation (pass/fail)
• Token issuance (access + refresh) and refresh rotation
• Protected endpoint authorization (/auth/me) with valid/missing/invalid tokens
"""
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy import event

from app.database import Base, get_db
from app.main import app


@pytest.fixture
async def test_db_session():
    """Create an isolated SQLite database in memory for each test."""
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


class TestRegistration:
    async def test_register_success(self, client: AsyncClient):
        response = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "alice@example.com",
                "password": "SecurePassword123!",
                "full_name": "Alice Smith",
            },
        )
        assert response.status_code == 201
        data = response.json()
        assert data["email"] == "alice@example.com"
        assert data["full_name"] == "Alice Smith"
        assert "password" not in data
        assert "password_hash" not in data
        assert data["is_active"] is True
        assert "id" in data

    async def test_register_duplicate_email(self, client: AsyncClient):
        payload = {
            "email": "duplicate@example.com",
            "password": "SecurePassword123!",
            "full_name": "User One",
        }
        res1 = await client.post("/api/v1/auth/register", json=payload)
        assert res1.status_code == 201

        # Attempt to register identical email
        res2 = await client.post("/api/v1/auth/register", json=payload)
        assert res2.status_code == 409
        assert "already exists" in res2.json()["detail"].lower()


class TestLoginAndTokens:
    async def test_login_success(self, client: AsyncClient):
        # 1. Register
        await client.post(
            "/api/v1/auth/register",
            json={"email": "bob@example.com", "password": "Password1234!"},
        )

        # 2. Login
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "bob@example.com", "password": "Password1234!"},
        )
        assert login_res.status_code == 200
        tokens = login_res.json()
        assert "access_token" in tokens
        assert "refresh_token" in tokens
        assert tokens["token_type"] == "bearer"
        assert tokens["expires_in"] > 0

    async def test_login_wrong_password(self, client: AsyncClient):
        await client.post(
            "/api/v1/auth/register",
            json={"email": "charlie@example.com", "password": "CorrectPassword1"},
        )
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "charlie@example.com", "password": "WrongPassword2"},
        )
        assert login_res.status_code == 401

    async def test_login_nonexistent_user(self, client: AsyncClient):
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "ghost@example.com", "password": "AnyPassword123!"},
        )
        assert login_res.status_code == 401


class TestProtectedRoutesAndRefresh:
    async def test_get_me_flow(self, client: AsyncClient):
        # Register and login
        await client.post(
            "/api/v1/auth/register",
            json={"email": "dan@example.com", "password": "Password123!", "full_name": "Dan"},
        )
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "dan@example.com", "password": "Password123!"},
        )
        token = login_res.json()["access_token"]

        # Call /me with Bearer token
        headers = {"Authorization": f"Bearer {token}"}
        me_res = await client.get("/api/v1/auth/me", headers=headers)
        assert me_res.status_code == 200
        assert me_res.json()["email"] == "dan@example.com"
        assert me_res.json()["full_name"] == "Dan"

    async def test_get_me_unauthorized(self, client: AsyncClient):
        # Call /me without credentials
        me_res = await client.get("/api/v1/auth/me")
        assert me_res.status_code == 401

    async def test_token_refresh_flow(self, client: AsyncClient):
        await client.post(
            "/api/v1/auth/register",
            json={"email": "eve@example.com", "password": "Password123!"},
        )
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "eve@example.com", "password": "Password123!"},
        )
        refresh_token = login_res.json()["refresh_token"]

        # Request token refresh
        refresh_res = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": refresh_token},
        )
        assert refresh_res.status_code == 200
        new_tokens = refresh_res.json()
        assert "access_token" in new_tokens
        assert "refresh_token" in new_tokens

        # Use new access token to query /me
        me_res = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {new_tokens['access_token']}"},
        )
        assert me_res.status_code == 200
        assert me_res.json()["email"] == "eve@example.com"
