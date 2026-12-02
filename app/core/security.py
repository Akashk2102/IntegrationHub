"""
app/core/security.py — JWT tokens + Fernet credential encryption.

Concepts taught here
────────────────────
JWT (JSON Web Token)
  A signed, compact token: base64(header).base64(payload).signature
  Anyone can DECODE it, but only the holder of SECRET_KEY can VERIFY it.
  → Never put secrets inside the JWT payload.

Fernet symmetric encryption
  A wrapper around AES-128-CBC + HMAC-SHA256.
  Encrypt:  plaintext  → ciphertext (safe to store in DB)
  Decrypt:  ciphertext → plaintext  (only on the server, never sent to client)

Password hashing (bcrypt)
  passlib 1.7.4 is incompatible with bcrypt ≥ 4.x (the newer C extension
  changed its API).  We call the bcrypt library directly to stay compatible
  with any installed bcrypt version while keeping the same hash format.
"""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any

import bcrypt
from cryptography.fernet import Fernet, InvalidToken
from jose import JWTError, jwt

from app.config import get_settings
from app.core.exceptions import InvalidTokenError, CredentialError

settings = get_settings()

# ── Password hashing (bcrypt direct — avoids passlib/bcrypt version mismatch) ─

def hash_password(plain: str) -> str:
    """Return a bcrypt hash of *plain*.  Safe to store; never reversible."""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(plain.encode(), salt).decode()


def verify_password(plain: str, hashed: str) -> bool:
    """Return True if *plain* matches the stored *hashed* value."""
    return bcrypt.checkpw(plain.encode(), hashed.encode())


# ── JWT ───────────────────────────────────────────────────────────────────────

def _now_utc() -> datetime:
    return datetime.now(tz=timezone.utc)


def create_access_token(
    subject: str,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """
    Create a short-lived JWT access token.

    subject  — typically the user's UUID as a string
    Claims:
      sub  — subject
      exp  — expiry timestamp
      iat  — issued-at timestamp
      type — "access" (prevents refresh tokens being used as access tokens)
    """
    expire = _now_utc() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    payload: dict[str, Any] = {
        "sub": subject,
        "exp": expire,
        "iat": _now_utc(),
        "type": "access",
        **(extra_claims or {}),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(subject: str) -> str:
    """
    Create a long-lived JWT refresh token.
    type="refresh" ensures it cannot be used in place of an access token.
    """
    expire = _now_utc() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    payload: dict[str, Any] = {
        "sub": subject,
        "exp": expire,
        "iat": _now_utc(),
        "type": "refresh",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_token(token: str, expected_type: str = "access") -> dict[str, Any]:
    """
    Decode and validate a JWT.

    Raises InvalidTokenError if the token is malformed, expired, or the
    wrong type.  Never swallow JWTError silently.
    """
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
        )
    except JWTError as exc:
        raise InvalidTokenError(f"JWT decode failed: {exc}") from exc

    if payload.get("type") != expected_type:
        raise InvalidTokenError(
            f"Expected token type '{expected_type}', got '{payload.get('type')}'"
        )
    return payload


# ── Fernet credential encryption ──────────────────────────────────────────────

def _get_fernet() -> Fernet:
    """Return a Fernet instance using the configured encryption key."""
    key = settings.CREDENTIAL_ENCRYPTION_KEY
    if isinstance(key, str):
        key = key.encode()
    return Fernet(key)


def encrypt_secret(plaintext: str) -> str:
    """
    Encrypt a credential value for safe DB storage.
    Returns a base64url-encoded ciphertext string.

    Key design: the encryption key lives only in env vars / secrets manager,
    never in the database — so a DB dump alone cannot reveal credentials.
    """
    try:
        f = _get_fernet()
        return f.encrypt(plaintext.encode()).decode()
    except Exception as exc:
        raise CredentialError(f"Encryption failed: {exc}") from exc


def decrypt_secret(ciphertext: str) -> str:
    """
    Decrypt a stored credential value.
    Raises CredentialError if the ciphertext is tampered or the key rotated.
    """
    try:
        f = _get_fernet()
        return f.decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise CredentialError(
            "Decryption failed — possible key mismatch or data tampering."
        ) from exc


# ── OAuth 2.0 PKCE & State Helpers ────────────────────────────────────────────


def generate_oauth_state() -> str:
    """Generate a cryptographically secure random token for CSRF state validation."""
    return secrets.token_urlsafe(32)


def generate_pkce_pair() -> tuple[str, str]:
    """
    Generate a PKCE (RFC 7636) code_verifier and corresponding code_challenge.
    Returns:
        (code_verifier, code_challenge)
    """
    code_verifier = secrets.token_urlsafe(64)
    # S256 challenge calculation: BASE64URL-ENCODE(SHA256(ASCII(code_verifier)))
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return code_verifier, code_challenge
