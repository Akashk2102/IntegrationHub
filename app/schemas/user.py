"""
app/schemas/user.py — Pydantic models for user request/response validation.

Concepts taught:
• Schema vs Model separation: ORM models represent DB persistence;
  Pydantic schemas enforce API contracts, input validation, and output filtering.
• Sensitive data masking: Never return password_hash to the client.
"""
from datetime import datetime
from pydantic import BaseModel, ConfigDict, EmailStr, Field


# ── Requests ──────────────────────────────────────────────────────────────────

class UserCreate(BaseModel):
    """Payload for user registration."""
    email: EmailStr = Field(..., description="User's unique email address")
    password: str = Field(..., min_length=8, max_length=128, description="Plaintext password (min 8 chars)")
    full_name: str | None = Field(None, max_length=255, description="Optional display name")


class UserLogin(BaseModel):
    """Payload for user login."""
    email: EmailStr
    password: str


class TokenRefreshRequest(BaseModel):
    """Payload for exchanging a refresh token for a new access token."""
    refresh_token: str = Field(..., description="Valid, unexpired refresh JWT")


# ── Responses ─────────────────────────────────────────────────────────────────

class UserResponse(BaseModel):
    """Safe user profile response — password_hash is strictly excluded."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str | None = None
    is_active: bool
    is_verified: bool
    created_at: datetime
    updated_at: datetime


class Token(BaseModel):
    """Standard OAuth 2.0 / JWT bearer token response."""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(..., description="Lifetime of access_token in seconds")
