"""
app/connectors/stripe.py — Stripe API Connector.
"""
import hashlib
import hmac
import time
from typing import Any
import httpx

from app.connectors.base import BaseConnector, get_header_ci
from app.models.integration import AuthType


class StripeConnector(BaseConnector):
    service_name = "stripe"
    display_name = "Stripe"
    description = "Payment processing platform for online businesses and recurring subscriptions."
    default_base_url = "https://api.stripe.com"
    supported_auth_types = [AuthType.API_KEY]
    docs_url = "https://docs.stripe.com/api"

    def build_auth_headers(self, credentials: dict[str, Any]) -> dict[str, str]:
        api_key = credentials.get("api_key") or credentials.get("access_token")
        if not api_key:
            return {}
        return {
            "Authorization": f"Bearer {api_key}",
        }

    async def test_connection(
        self,
        client: httpx.AsyncClient,
        base_url: str | None,
        credentials: dict[str, Any],
    ) -> tuple[bool, str]:
        url = f"{base_url or self.default_base_url}/v1/balance"
        headers = self.build_auth_headers(credentials)
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                return True, "Successfully verified Stripe API key and fetched account balance."
            return False, f"Stripe authentication failed (HTTP {resp.status_code}): {resp.text}"
        except httpx.RequestError as exc:
            return False, f"Network error contacting Stripe: {exc}"

    # ── Webhook Verification & Metadata ───────────────────────────────────────

    def verify_webhook_signature(
        self,
        raw_body: bytes,
        headers: dict[str, str],
        secret: str,
        tolerance_seconds: int = 300,
    ) -> bool:
        """
        Verify Stripe's `Stripe-Signature: t=<ts>,v1=<sig>` header.
        Computes HMAC-SHA256 over `<t>.<raw_body>` and checks replay timestamp.
        """
        sig_header = get_header_ci(headers, "Stripe-Signature")
        if not sig_header:
            return False

        timestamp_str: str | None = None
        v1_signatures: list[str] = []
        for part in sig_header.split(","):
            part = part.strip()
            if "=" not in part:
                continue
            key, val = part.split("=", 1)
            if key == "t":
                timestamp_str = val
            elif key == "v1":
                v1_signatures.append(val)

        if not timestamp_str or not v1_signatures:
            return False

        try:
            ts = int(timestamp_str)
        except ValueError:
            return False

        if abs(int(time.time()) - ts) > tolerance_seconds:
            return False

        signed_payload = f"{timestamp_str}.".encode("utf-8") + raw_body
        expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, sig) for sig in v1_signatures)

    def extract_webhook_metadata(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[str | None, str | None]:
        event_id = payload.get("id")
        event_type = payload.get("type")
        return (str(event_id) if event_id else None, str(event_type) if event_type else None)
