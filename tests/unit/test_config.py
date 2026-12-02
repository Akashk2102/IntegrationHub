"""
tests/unit/test_config.py — Verify Settings loads and validates correctly.
"""
import os
from cryptography.fernet import Fernet

os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ.setdefault("SECRET_KEY", "test_secret_key_not_for_production_32x")

from app.config import Settings


class TestSettings:
    def test_defaults_load(self):
        s = Settings()
        assert s.APP_NAME == "IntegrationHub"
        assert s.API_V1_PREFIX == "/api/v1"
        assert s.ACCESS_TOKEN_EXPIRE_MINUTES == 30

    def test_environment_override(self, monkeypatch):
        monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60")
        s = Settings()
        assert s.ACCESS_TOKEN_EXPIRE_MINUTES == 60

    def test_debug_defaults_false(self):
        s = Settings()
        assert s.DEBUG is False
