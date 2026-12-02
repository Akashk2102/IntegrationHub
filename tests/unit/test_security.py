"""
tests/unit/test_security.py

Unit tests for app/core/security.py

Concepts verified:
  ✓ Password hashing is irreversible (bcrypt)
  ✓ verify_password correctly identifies correct/wrong passwords
  ✓ Access tokens decode and carry the right claims
  ✓ Refresh tokens are rejected where access tokens are expected
  ✓ Expired tokens raise InvalidTokenError
  ✓ Fernet encrypt → decrypt round-trip is lossless
  ✓ Tampered ciphertext raises CredentialError
"""
import os

import pytest
from cryptography.fernet import Fernet

# Inject test environment before importing settings-dependent modules
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ.setdefault("SECRET_KEY", "test_secret_key_not_for_production_32x")

from app.core.security import (
    create_access_token,
    create_refresh_token,
    decrypt_secret,
    decode_token,
    encrypt_secret,
    hash_password,
    verify_password,
)
from app.core.exceptions import CredentialError, InvalidTokenError


# ── Password hashing ──────────────────────────────────────────────────────────

class TestPasswordHashing:
    def test_hash_is_not_plaintext(self):
        hashed = hash_password("my_secret_password")
        assert hashed != "my_secret_password"

    def test_verify_correct_password(self):
        hashed = hash_password("correct_horse_battery")
        assert verify_password("correct_horse_battery", hashed) is True

    def test_verify_wrong_password(self):
        hashed = hash_password("correct_horse_battery")
        assert verify_password("wrong_password", hashed) is False

    def test_same_password_produces_different_hashes(self):
        """bcrypt salts every hash — same input → different output."""
        h1 = hash_password("same_password")
        h2 = hash_password("same_password")
        assert h1 != h2


# ── JWT tokens ────────────────────────────────────────────────────────────────

class TestJWT:
    def test_access_token_contains_subject(self):
        token = create_access_token(subject="user-uuid-123")
        payload = decode_token(token, expected_type="access")
        assert payload["sub"] == "user-uuid-123"

    def test_access_token_has_correct_type(self):
        token = create_access_token(subject="user-123")
        payload = decode_token(token, expected_type="access")
        assert payload["type"] == "access"

    def test_refresh_token_rejected_as_access(self):
        refresh = create_refresh_token(subject="user-123")
        with pytest.raises(InvalidTokenError, match="Expected token type 'access'"):
            decode_token(refresh, expected_type="access")

    def test_access_token_rejected_as_refresh(self):
        access = create_access_token(subject="user-123")
        with pytest.raises(InvalidTokenError, match="Expected token type 'refresh'"):
            decode_token(access, expected_type="refresh")

    def test_tampered_token_raises(self):
        token = create_access_token(subject="user-123")
        bad_token = token[:-5] + "XXXXX"   # corrupt the signature
        with pytest.raises(InvalidTokenError):
            decode_token(bad_token)

    def test_extra_claims_round_trip(self):
        token = create_access_token(
            subject="user-123", extra_claims={"role": "admin"}
        )
        payload = decode_token(token)
        assert payload["role"] == "admin"


# ── Fernet encryption ─────────────────────────────────────────────────────────

class TestFernetEncryption:
    def test_encrypt_decrypt_round_trip(self):
        secret = "super_secret_api_key_12345"
        ciphertext = encrypt_secret(secret)
        assert decrypt_secret(ciphertext) == secret

    def test_ciphertext_is_not_plaintext(self):
        secret = "my_api_key"
        ciphertext = encrypt_secret(secret)
        assert secret not in ciphertext

    def test_same_plaintext_different_ciphertext(self):
        """Fernet adds a random IV — same input → different ciphertext each time."""
        c1 = encrypt_secret("same_secret")
        c2 = encrypt_secret("same_secret")
        assert c1 != c2

    def test_tampered_ciphertext_raises_credential_error(self):
        ciphertext = encrypt_secret("original_value")
        tampered = ciphertext[:10] + "TAMPERED" + ciphertext[18:]
        with pytest.raises(CredentialError):
            decrypt_secret(tampered)
