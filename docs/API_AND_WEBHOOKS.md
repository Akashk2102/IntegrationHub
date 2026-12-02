# IntegrationHub API & Webhook Reference

Interactive OpenAPI/Swagger documentation is served automatically at `/docs` (and ReDoc at `/redoc`).

Base API prefix: `/api/v1`

---

## Authentication (`/api/v1/auth`)

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `POST` | `/auth/register` | Public | Create user account (`email`, `password`, optional `full_name`) |
| `POST` | `/auth/login` | Public | Exchange credentials for `access_token` (30m) + `refresh_token` (7d) |
| `POST` | `/auth/refresh` | Public | Exchange `refresh_token` for a fresh token pair |
| `GET` | `/auth/me` | Bearer | Return authenticated user profile |

---

## Integrations & OAuth 2.0 (`/api/v1/integrations`)

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/integrations/services` | Public | List supported connectors (`github`, `stripe`, `slack`) and auth types |
| `GET` | `/integrations` | Bearer | List integrations owned by current user |
| `POST` | `/integrations` | Bearer | Create integration (`service_name`, `auth_type`, optional `api_key`, `webhook_secret`, `config`) |
| `GET` | `/integrations/{id}` | Bearer | Inspect integration metadata (`has_credential`, `has_webhook_secret`, never plaintext) |
| `PATCH` | `/integrations/{id}` | Bearer | Update `display_name`, `config`, `status`, or rotate `webhook_secret` |
| `DELETE` | `/integrations/{id}` | Bearer | Delete integration and cascade credentials/requests/webhooks |
| `POST` | `/integrations/{id}/test` | Bearer | Probe live upstream connectivity; updates status to `active` or `error` |
| `GET` | `/integrations/{id}/oauth/authorize` | Bearer | Generate provider OAuth 2.0 authorization URL with CSRF `state` |
| `GET` | `/integrations/oauth/callback` | Public | Handle OAuth 2.0 callback (`code`, `state`) and store encrypted tokens |

---

## API Request Execution & Retries (`/api/v1/requests`)

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `POST` | `/requests` | Bearer | Execute outbound API call (supports transforms, `idempotency_key`, `auto_retry`) |
| `GET` | `/requests` | Bearer | List request history (filterable by `integration_id`, `status`, `limit`, `offset`) |
| `GET` | `/requests/{id}` | Bearer | Full audit detail including redacted request headers, payloads, and `retry_logs` |
| `POST` | `/requests/{id}/retry` | Bearer | Manually re-dispatch a `failed` or `dead` request |
| `GET` | `/requests/{id}/retries` | Bearer | Ordered per-attempt `RetryLog` timeline |

---

## Data Transformation (`/api/v1/transforms`)

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/transforms/functions` | Public | List built-in converters (`cents_to_dollars`, `dollars_to_cents`, `iso_to_timestamp`, etc.) |
| `POST` | `/transforms/preview` | Bearer | Test mapping `rules` and `template` against sample JSON without making network calls |

---

## Webhooks (`/api/v1/webhooks`)

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `POST` | `/webhooks/{service}/{integration_id}` | HMAC | Public inbound webhook receiver for external providers |
| `GET` | `/webhooks/events` | Bearer | List received webhook events (filterable by `integration_id`, `status`) |
| `GET` | `/webhooks/events/{event_id}` | Bearer | Inspect raw payload, sanitized headers, and verification status |

### Supported Webhook Signature Schemes

| Service | Signature Header | Signed Payload Formula | Replay Protection | Event ID / Type Extraction |
|---|---|---|---|---|
| **GitHub** | `X-Hub-Signature-256: sha256=<hex>` | `HMAC-SHA256(secret, raw_body)` | — | `X-GitHub-Delivery` / `X-GitHub-Event` + `action` |
| **Stripe** | `Stripe-Signature: t=<ts>,v1=<hex>` | `HMAC-SHA256(secret, "<ts>." + raw_body)` | ±300s timestamp window | `payload.id` / `payload.type` |
| **Slack** | `X-Slack-Signature: v0=<hex>` | `HMAC-SHA256(secret, "v0:" + ts + ":" + raw_body)` | ±300s via `X-Slack-Request-Timestamp` | `payload.event_id` / `payload.event.type` |

---

## Monitoring & Health (`/api/v1/monitor`, `/health`)

| Method | Endpoint | Auth | Description |
|---|---|---|---|
| `GET` | `/monitor/summary` | Bearer | Aggregated counts, success rate %, avg latency, retries, and webhook stats |
| `GET` | `/monitor/integrations` | Bearer | Per-integration health, traffic, and error rates |
| `GET` | `/monitor/requests/stats` | Bearer | HTTP status code distribution and recent failures |
| `GET` | `/health` | Public | Liveness probe |
| `GET` | `/health/ready` | Public | Readiness probe verifying database and Redis connectivity |
