"""
app/config.py — Centralised settings via pydantic-settings.

All values are read from environment variables or a .env file.
Pydantic validates types and raises on startup if required vars are missing.
"""
from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # ── App ──────────────────────────────────────────────────────────────────
    APP_NAME: str = "IntegrationHub"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = False

    # ── API ──────────────────────────────────────────────────────────────────
    API_V1_PREFIX: str = "/api/v1"
    # Comma-separated allowed origins
    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:8000"

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors(cls, v: str) -> str:
        return v  # kept as string; parsed in main.py

    # ── Database ─────────────────────────────────────────────────────────────
    # Format: postgresql+asyncpg://user:password@host:port/dbname
    DATABASE_URL: str = (
        "postgresql+asyncpg://hub_user:hub_pass@localhost:5432/integrationhub"
    )

    # ── Redis ─────────────────────────────────────────────────────────────────
    REDIS_URL: str = "redis://localhost:6379/0"

    # ── Security ──────────────────────────────────────────────────────────────
    # Generate with: openssl rand -hex 32
    SECRET_KEY: str = "CHANGE_ME_IN_PRODUCTION_use_openssl_rand_hex_32"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Fernet key for encrypting stored credentials (base64-encoded 32 bytes)
    # Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    CREDENTIAL_ENCRYPTION_KEY: str = "CHANGE_ME_generate_with_Fernet_generate_key"

    # ── OAuth 2.0 Provider Credentials ─────────────────────────────────────────
    OAUTH_REDIRECT_BASE_URL: str = "http://localhost:8000/api/v1/integrations/oauth/callback"

    GITHUB_CLIENT_ID: str = "mock_github_client_id"
    GITHUB_CLIENT_SECRET: str = "mock_github_client_secret"
    GITHUB_OAUTH_SCOPES: str = "read:user,repo"

    SLACK_CLIENT_ID: str = "mock_slack_client_id"
    SLACK_CLIENT_SECRET: str = "mock_slack_client_secret"
    SLACK_OAUTH_SCOPES: str = "channels:read,chat:write"

    # ── External service timeouts ─────────────────────────────────────────────
    HTTP_TIMEOUT_SECONDS: float = 30.0
    HTTP_MAX_CONNECTIONS: int = 100

    # ── Retry ─────────────────────────────────────────────────────────────────
    RETRY_MAX_ATTEMPTS: int = 5
    RETRY_BASE_DELAY_SECONDS: float = 1.0
    RETRY_MAX_DELAY_SECONDS: float = 60.0

    # ── Rate limiting ─────────────────────────────────────────────────────────
    RATE_LIMIT_PER_MINUTE: int = 60

    # ── Idempotency ───────────────────────────────────────────────────────────
    IDEMPOTENCY_KEY_TTL_SECONDS: int = 86_400  # 24 h


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings singleton.  Use as a FastAPI dependency."""
    return Settings()
