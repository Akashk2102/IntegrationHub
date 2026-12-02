"""
app/dependencies.py — Shared FastAPI dependency injectors.

Key dependencies:
• get_db — Yields an active async SQLAlchemy session per request
• get_current_user — Extracts and validates the Bearer JWT from Authorization header
• get_current_active_user — Verifies that the authenticated user account is active
"""
from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.exceptions import AuthenticationError, InvalidTokenError, NotFoundError
from app.core.security import decode_token
from app.database import get_db
from app.models.user import User

settings = get_settings()

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_PREFIX}/auth/login"
)


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """
    Validate the incoming Authorization Bearer JWT and return the database User.
    Raises AuthenticationError / InvalidTokenError on invalid or expired tokens.
    """
    payload = decode_token(token, expected_type="access")
    user_id = payload.get("sub")
    if not user_id:
        raise InvalidTokenError("Access token missing subject.")

    stmt = select(User).where(User.id == user_id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if not user:
        raise NotFoundError("User no longer exists.")

    return user


async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """
    Ensure the authenticated user is active.
    """
    if not current_user.is_active:
        raise AuthenticationError("Account is inactive.")
    return current_user
