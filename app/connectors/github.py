"""
app/connectors/github.py — GitHub API Connector.
"""
from typing import Any
import hashlib
import hmac
import httpx

from app.connectors.base import BaseConnector, get_header_ci
from app.models.integration import AuthType


class GitHubConnector(BaseConnector):
    service_name = "github"
    display_name = "GitHub"
    description = "Connect to GitHub repositories, pull requests, issues, and user profiles."
    default_base_url = "https://api.github.com"
    supported_auth_types = [AuthType.OAUTH2, AuthType.API_KEY]
    docs_url = "https://docs.github.com/en/rest"

    def build_auth_headers(self, credentials: dict[str, Any]) -> dict[str, str]:
        token = credentials.get("access_token") or credentials.get("api_key")
        if not token:
            return {}
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def test_connection(
        self,
        client: httpx.AsyncClient,
        base_url: str | None,
        credentials: dict[str, Any],
    ) -> tuple[bool, str]:
        url = f"{base_url or self.default_base_url}/user"
        headers = self.build_auth_headers(credentials)
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                user_login = resp.json().get("login", "unknown")
                return True, f"Successfully authenticated as GitHub user '{user_login}'"
            return False, f"GitHub authentication failed (HTTP {resp.status_code}): {resp.text}"
        except httpx.RequestError as exc:
            return False, f"Network error contacting GitHub: {exc}"

    def get_authorization_url(
        self,
        client_id: str,
        redirect_uri: str,
        state: str,
        scope: str | None = None,
        code_challenge: str | None = None,
    ) -> str:
        base = "https://github.com/login/oauth/authorize"
        scopes = scope or "read:user,repo"
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scopes,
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
        url = "https://github.com/login/oauth/access_token"
        headers = {"Accept": "application/json"}
        payload = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        }
        resp = await client.post(url, json=payload, headers=headers)
        data = resp.json()
        if "error" in data:
            raise ValueError(f"GitHub token exchange error: {data.get('error_description', data['error'])}")
        return data

    async def refresh_access_token(
        self,
        client: httpx.AsyncClient,
        client_id: str,
        client_secret: str,
        refresh_token: str,
    ) -> dict[str, Any]:
        url = "https://github.com/login/oauth/access_token"
        headers = {"Accept": "application/json"}
        payload = {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        resp = await client.post(url, json=payload, headers=headers)
        data = resp.json()
        if "error" in data:
            raise ValueError(f"GitHub token refresh error: {data.get('error_description', data['error'])}")
        return data

    # ── Webhook Verification & Metadata ───────────────────────────────────────

    def verify_webhook_signature(
        self,
        raw_body: bytes,
        headers: dict[str, str],
        secret: str,
    ) -> bool:
        """
        Verify GitHub's `X-Hub-Signature-256: sha256=<hex>` header.
        """
        sig_header = get_header_ci(headers, "X-Hub-Signature-256")
        if not sig_header or not sig_header.startswith("sha256="):
            return False
        provided = sig_header[len("sha256="):]
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, provided)

    def extract_webhook_metadata(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[str | None, str | None]:
        delivery_id = get_header_ci(headers, "X-GitHub-Delivery")
        event_name = get_header_ci(headers, "X-GitHub-Event")
        action = payload.get("action")
        event_type = f"{event_name}.{action}" if event_name and action else (event_name or action)
        return (delivery_id, str(event_type) if event_type else None)
