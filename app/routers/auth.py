"""
app/routers/auth.py — Authentication endpoints.

Routes:
  POST /api/v1/auth/register  — Create a new user account
  POST /api/v1/auth/login     — Authenticate and receive JWT access & refresh tokens
  POST /api/v1/auth/refresh   — Exchange a refresh token for new tokens
  GET  /api/v1/auth/me        — Retrieve the authenticated user's profile
"""
from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_active_user
from app.models.user import User
from app.schemas.user import (
    Token,
    TokenRefreshRequest,
    UserCreate,
    UserLogin,
    UserResponse,
)
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user",
)
async def register(
    data: UserCreate,
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Register a new user account. Returns safe user data without password hash."""
    service = AuthService(db)
    user = await service.register_user(data)
    return UserResponse.model_validate(user)


@router.post(
    "/login",
    response_model=Token,
    summary="Login and obtain JWT tokens",
)
async def login(
    data: UserLogin,
    db: AsyncSession = Depends(get_db),
) -> Token:
    """Authenticate with email and password to receive access and refresh tokens."""
    service = AuthService(db)
    user = await service.authenticate_user(email=data.email, password=data.password)
    return service.issue_tokens(user)


@router.post(
    "/refresh",
    response_model=Token,
    summary="Refresh access token",
)
async def refresh_token(
    data: TokenRefreshRequest,
    db: AsyncSession = Depends(get_db),
) -> Token:
    """Submit a valid refresh token to obtain a fresh token pair."""
    service = AuthService(db)
    return await service.refresh_tokens(data.refresh_token)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user profile",
)
async def get_me(
    current_user: User = Depends(get_current_active_user),
) -> UserResponse:
    """Fetch profile of currently authenticated user."""
    return UserResponse.model_validate(current_user)
