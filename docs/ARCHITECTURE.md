# IntegrationHub Architecture & Lifecycle Guide

## System Architecture

```mermaid
flowchart TD
    subgraph Client["Client & UI Layer"]
        UI["Dashboard UI (/dashboard)"]
        ClientApp["External / Internal API Clients"]
    end

    subgraph Edge["FastAPI Gateway & Middleware"]
        MW["RequestContextMiddleware (X-Request-ID, timing)"]
        AuthR["/api/v1/auth"]
        IntR["/api/v1/integrations"]
        ReqR["/api/v1/requests"]
        TxR["/api/v1/transforms"]
        WhR["/api/v1/webhooks"]
        MonR["/api/v1/monitor"]
    end

    subgraph Services["Core Service Layer"]
        AuthS["AuthService (bcrypt + JWT)"]
        CredS["CredentialService (Fernet AES-128 + HMAC)"]
        OAuthS["OAuthService (PKCE + auto-refresh)"]
        ExecS["ExecutorService"]
        TxS["TransformerService"]
        RetryS["RetryService (exp backoff + Retry-After)"]
        WhS["WebhookService (HMAC verify + dedup)"]
        MonS["MonitorService"]
    end

    subgraph Connectors["Connector Registry"]
        GitHub["GitHubConnector"]
        Stripe["StripeConnector"]
        Slack["SlackConnector"]
    end

    subgraph Data["Persistence & Coordination"]
        PG[("PostgreSQL (Users, Integrations, Credentials, ApiRequests, RetryLogs, WebhookEvents)")]
        Redis[("Redis (OAuth State, Rate Limits, Idempotency, Webhook Dedup)")]
    end

    UI --> Edge
    ClientApp --> Edge
    Edge --> MW --> Services
    Services --> Connectors
    Services --> PG
    Services --> Redis
```

---

## 1. Outbound HTTP Request Lifecycle

1. **Ingress & Correlation**: `RequestContextMiddleware` (`app/core/middleware.py`) attaches `X-Request-ID` and binds `request_id`, `method`, and `path` to `structlog.contextvars`.
2. **Authentication & Tenant Isolation**: `get_current_active_user` validates the Bearer JWT (`type="access"`), ensuring all database lookups filter by `Integration.user_id == current_user.id`.
3. **Request Normalization**: `ExecutorService.execute_request` (`app/services/executor_service.py`) optionally reshapes `body` using `TransformerService.transform(...)`.
4. **Idempotency Check**: If `idempotency_key` is provided, `ExecutorService._check_idempotency` verifies `(method, target_url, request_body)` against prior `ApiRequest` records. Identical requests replay immediately (`replayed=True`); conflicting payloads raise `409 Conflict`.
5. **Rate Limiting**: `RateLimiter.enforce` checks the per-integration Redis fixed-window counter (`ratelimit:integration:{id}:{bucket}`), returning `429 Too Many Requests` when exceeded.
6. **Credential Resolution**: `CredentialService` decrypts Fernet ciphertext from `credentials.encrypted_value` in transient memory; OAuth 2.0 integrations pass through `OAuthService.get_valid_access_token` which auto-refreshes expiring tokens (`< 300s` remaining).
7. **Execution & Retries**: `dispatch_http_attempt` (or `RetryService.execute_with_retries` when `auto_retry=True`) sends the request via `httpx.AsyncClient` with configured timeout (`HTTP_TIMEOUT_SECONDS`), logging every attempt to `retry_logs` and redacting `Authorization` headers in `api_requests.request_headers`.
8. **Response Normalization**: If `response_transform` is supplied (or configured on the integration) and the upstream call succeeds, `TransformerService` normalizes the returned JSON while keeping `raw_body` available.

---

## 2. OAuth 2.0 Authorization Code + PKCE Flow

1. Client calls `GET /api/v1/integrations/{id}/oauth/authorize`.
2. `OAuthService` generates a random `state` token and RFC 7636 PKCE pair (`code_verifier`, `code_challenge`), storing `{integration_id, user_id, service_name, code_verifier}` in Redis with a 600s TTL.
3. User authorizes on the external provider's consent page; provider redirects to `GET /api/v1/integrations/oauth/callback?code=...&state=...`.
4. `OAuthService.process_callback` pops the single-use `state` from Redis (rejecting replayed/tampered states with `400`), exchanges `code` for tokens, encrypts the token payload with Fernet, and marks the integration `ACTIVE`.

---

## 3. Webhook Delivery & Security Lifecycle

1. External service sends `POST /api/v1/webhooks/{service}/{integration_id}`.
2. FastAPI reads the **raw request bytes** (`await request.body()`) before JSON parsing so formatting/whitespace differences never invalidate HMAC digests.
3. If `integration.webhook_secret` is set, the connector verifies the provider signature with `hmac.compare_digest` (and timestamp tolerance for Stripe/Slack). Invalid signatures return `401 Unauthorized`.
4. `WebhookService` extracts `(external_event_id, event_type)` and checks Redis + PostgreSQL for duplicates; duplicates return `200 OK` (`duplicate=True`) to stop upstream retries.
5. New events are persisted immediately as `RECEIVED`, optionally transformed, and transitioned to `PROCESSED` (or `FAILED`).

---

## 4. Retry & Exponential Backoff Behavior

- **Retryable (transient)**: HTTP `429`, `500`, `502`, `503`, `504`, `httpx.TimeoutException`, `httpx.RequestError`.
- **Non-retryable (permanent)**: HTTP `400`, `401`, `403`, `404`, `422` stop immediately after Attempt 1.
- **Delay Formula**: `min(RETRY_MAX_DELAY_SECONDS, RETRY_BASE_DELAY_SECONDS * 2^(attempt - 1)) + jitter`, or honors numeric `Retry-After` headers when returned by upstream `429`/`503` responses.
- **Dead-Lettering**: Exhausting `max_attempts` transitions `ApiRequest.status` to `DEAD` and logs `RetryOutcome.DEAD` in `retry_logs`. Operators can manually trigger `POST /api/v1/requests/{id}/retry` at any time.
