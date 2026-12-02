"""
tests/conftest.py — Global fixtures and environment setup for all tests.
"""
import os
from cryptography.fernet import Fernet

# Set valid test keys BEFORE any application modules are imported
_test_fernet_key = Fernet.generate_key().decode()
os.environ["CREDENTIAL_ENCRYPTION_KEY"] = _test_fernet_key
os.environ["SECRET_KEY"] = "test_secret_key_integrationhub_32x_characters"

# Clear settings cache so new env vars take effect
from app.config import get_settings  # noqa: E402
get_settings.cache_clear()

# ── Compatibility patch: httpx 0.28.0 changed request.method to bytes in transport,
# which causes respx 0.21.1 Method pattern matching to fail ('GET' != b'GET').
try:
    from respx.patterns import Method
    _orig_method_parse = Method.parse

    def _patched_method_parse(self, request):
        val = _orig_method_parse(self, request)
        return val.decode("utf-8") if isinstance(val, bytes) else val

    Method.parse = _patched_method_parse
except ImportError:
    pass
