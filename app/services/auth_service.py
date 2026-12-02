"""
app/services/auth_service.py — User authentication & authorization logic.

Responsibilities:
• User registration with duplicate checking
• Credential verification (bcrypt comparison)
• Token issuance and refresh rotation
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidTokenError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.models.user import User
from app.schemas.user import Token, UserCreate

logger = get_logger(__name__)
settings = get_settings()


class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def register_user(self, data: UserCreate) -> User:
        """
        Create a new user account.
        Raises ConflictError if the email is already in use.
        """
        stmt = select(User).where(User.email == data.email.lower())
        result = await self.db.execute(stmt)
        if result.scalar_one_or_none():
            logger.warning("registration_email_conflict", email=data.email)
            raise ConflictError("An account with this email already exists.")

        hashed_pw = hash_password(data.password)
        user = User(
            email=data.email.lower(),
            full_name=data.full_name,
            password_hash=hashed_pw,
            is_active=True,
            is_verified=False,
        )
        self.db.add(user)
        await self.db.commit()
        await self.db.refresh(user)

        logger.info("user_registered", user_id=user.id, email=user.email)
        return user

    async def authenticate_user(self, email: str, password: str) -> User:
        """
        Authenticate a user by email and plaintext password.
        Raises AuthenticationError if credentials don't match or account is inactive.
        """
        stmt = select(User).where(User.email == email.lower())
        result = await self.db.execute(stmt)
        user = result.scalar_one_or_none()

        if not user or not verify_password(password, user.password_hash):
            logger.warning("auth_failed_invalid_credentials", email=email)
            raise AuthenticationError("Invalid email or password.")

        if not user.is_active:
            logger.warning("auth_failed_inactive_user", user_id=user.id)
            raise AuthenticationError("Account is inactive.")

        logger.info("user_authenticated", user_id=user.id)
        return user

    def issue_tokens(self, user: User) -> Token:
        """
        Generate both an access token and a refresh token for the user.
        """
        access_token = create_access_token(
            subject=user.id,
            extra_claims={"email": user.email},
        )
        refresh_token = create_refresh_token(subject=user.id)
        expires_in = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60

        return Token(
            access_token=access_token,
            refresh_token=refresh_token,
            token_type="bearer",
            expires_in=expires_in,
        )

    async def refresh_tokens(self, refresh_token_str: str) -> Token:
        """
        Validate a refresh token and issue a fresh pair of tokens.
        """
        payload = decode_token(refresh_token_str, expected_type="refresh")
        user_id = payload.get("sub")
        if not user_id:
            raise InvalidTokenError("Refresh token missing subject.")

        stmt = select(User).where(User.id == user_id)
        result = await self.db.execute(stmt)
        user = result.scalar_one_or_none()

        if not user:
            raise NotFoundError("User referenced in token no longer exists.")

        if not user.is_active:
            raise AuthenticationError("Account is inactive.")

        logger.info("tokens_refreshed", user_id=user.id)
        return self.issue_tokens(user)
