"""
app/connectors/slack.py — Slack API Connector.
"""
import hashlib
import hmac
import time
from typing import Any
import httpx

from app.connectors.base import BaseConnector, get_header_ci
from app.models.integration import AuthType


class SlackConnector(BaseConnector):
    service_name = "slack"
    display_name = "Slack"
    description = "Team communication and workflow notification messaging platform."
    default_base_url = "https://slack.com/api"
    supported_auth_types = [AuthType.OAUTH2, AuthType.API_KEY]
    docs_url = "https://api.slack.com/methods"

    def build_auth_headers(self, credentials: dict[str, Any]) -> dict[str, str]:
        token = credentials.get("access_token") or credentials.get("api_key")
        if not token:
            return {}
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        }

    async def test_connection(
        self,
        client: httpx.AsyncClient,
        base_url: str | None,
        credentials: dict[str, Any],
    ) -> tuple[bool, str]:
        url = f"{base_url or self.default_base_url}/auth.test"
        headers = self.build_auth_headers(credentials)
        try:
            resp = await client.post(url, headers=headers)
            data = resp.json() if resp.status_code == 200 else {}
            if data.get("ok"):
                bot_user = data.get("user", "bot")
                team = data.get("team", "workspace")
                return True, f"Successfully authenticated Slack bot '{bot_user}' in workspace '{team}'"
            return False, f"Slack authentication failed: {data.get('error', resp.text)}"
        except httpx.RequestError as exc:
            return False, f"Network error contacting Slack: {exc}"

    def get_authorization_url(
        self,
        client_id: str,
        redirect_uri: str,
        state: str,
        scope: str | None = None,
        code_challenge: str | None = None,
    ) -> str:
        base = "https://slack.com/oauth/v2/authorize"
        scopes = scope or "channels:read,chat:write"
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "user_scope": scopes,
            "state": state,
        }
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return f"{base}?{query}"

    async def exchange_code_for_tokens(
        self,
        client: httpx.AsyncClient,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
        code_verifier: str | None = None,
    ) -> dict[str, Any]:
        url = "https://slack.com/api/oauth.v2.access"
        data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        }
        resp = await client.post(url, data=data)
        res_json = resp.json()
        if not res_json.get("ok"):
            raise ValueError(f"Slack OAuth exchange failed: {res_json.get('error')}")
        return res_json

    async def refresh_access_token(
        self,
        client: httpx.AsyncClient,
        client_id: str,
        client_secret: str,
        refresh_token: str,
    ) -> dict[str, Any]:
        url = "https://slack.com/api/oauth.v2.access"
        data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        resp = await client.post(url, data=data)
        res_json = resp.json()
        if not res_json.get("ok"):
            raise ValueError(f"Slack OAuth refresh failed: {res_json.get('error')}")
        return res_json

    # ── Webhook Verification & Metadata ───────────────────────────────────────

    def verify_webhook_signature(
        self,
        raw_body: bytes,
        headers: dict[str, str],
        secret: str,
        tolerance_seconds: int = 300,
    ) -> bool:
        """
        Verify Slack's `X-Slack-Signature: v0=<hex>` using `X-Slack-Request-Timestamp`.
        Base string: `v0:<timestamp>:<raw_body>`.
        """
        sig_header = get_header_ci(headers, "X-Slack-Signature")
        ts_header = get_header_ci(headers, "X-Slack-Request-Timestamp")
        if not sig_header or not ts_header or not sig_header.startswith("v0="):
            return False

        try:
            ts = int(ts_header)
        except ValueError:
            return False

        if abs(int(time.time()) - ts) > tolerance_seconds:
            return False

        provided = sig_header[len("v0="):]
        sig_basestring = f"v0:{ts_header}:".encode("utf-8") + raw_body
        expected = hmac.new(secret.encode("utf-8"), sig_basestring, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, provided)

    def extract_webhook_metadata(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[str | None, str | None]:
        event_id = payload.get("event_id")
        inner_event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
        event_type = inner_event.get("type") or payload.get("type")
        return (str(event_id) if event_id else None, str(event_type) if event_type else None)
