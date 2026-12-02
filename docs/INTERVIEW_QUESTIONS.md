# Senior Backend & API Integration Architect Interview Questions

## 1. Security & Credential Storage
**Q: Why encrypt API credentials with Fernet instead of hashing them like passwords?**  
**A:** Passwords only need verification (`bcrypt`), never recovery. Third-party API keys and OAuth tokens must be sent in outbound HTTP headers, so encryption must be reversible (`Fernet` = AES-128-CBC + HMAC-SHA256) using a key stored in the secrets manager outside the database.

**Q: Why enforce separate `"type": "access"` and `"type": "refresh"` claims in JWTs?**  
**A:** Without explicit token-type validation, an attacker who captures a long-lived refresh token could present it directly as a Bearer access token on protected endpoints.

---

## 2. OAuth 2.0
**Q: How does IntegrationHub prevent OAuth CSRF and authorization code interception?**  
**A:** `OAuthService` generates a cryptographically random `state` bound to `{user_id, integration_id, code_verifier}` in Redis with a short TTL and pops it immediately on callback (single-use). PKCE (`S256` code challenge) ensures a leaked `code` alone cannot be exchanged without `code_verifier`.

**Q: How do you handle expiring OAuth access tokens without failing user requests?**  
**A:** `OAuthService.get_valid_access_token` checks `expires_at` with a 300-second proactive buffer before dispatching a request, performs a `grant_type=refresh_token` exchange transparently, and updates the encrypted credential record in place.

---

## 3. Webhooks & Reliability
**Q: Why must webhook signature verification read `await request.body()` instead of re-serializing parsed JSON?**  
**A:** Re-serializing JSON alters whitespace, Unicode escaping, and key order, changing the HMAC digest. Constant-time comparison (`hmac.compare_digest`) against raw bytes prevents both signature mismatches and timing side-channel attacks.

**Q: How do you handle duplicate webhook deliveries safely?**  
**A:** Providers guarantee at-least-once delivery. IntegrationHub extracts the provider's unique event ID (`X-GitHub-Delivery`, Stripe `id`, Slack `event_id`), checks Redis + PostgreSQL, and returns `200 OK` (`duplicate=True`) without re-running side effects.

---

## 4. Retries, Rate Limits & Idempotency
**Q: Which HTTP status codes should be retried automatically, and which should not?**  
**A:** Retry transient failures (`429`, `500`, `502`, `503`, `504`, timeouts, network errors) using exponential backoff with jitter and honoring upstream `Retry-After`. Never auto-retry deterministic client errors (`400`, `401`, `403`, `404`, `422`), as retrying wastes quota and masks configuration bugs.

**Q: Why include a request fingerprint check on `idempotency_key`?**  
**A:** Returning a cached response when the caller accidentally reuses an idempotency key for a *different* charge amount or URL hides bugs. Comparing `(method, url, request_body)` and raising `409 Conflict` guarantees safe idempotency semantics.

---

## 5. Observability & Architecture
**Q: Why separate `ApiRequest` from `RetryLog` in the database schema?**  
**A:** `ApiRequest` represents the current state of the logical call (latency, final status, total `retry_count`), whereas `RetryLog` preserves an immutable timeline of every individual attempt (`503 -> 429 -> 200`, backoff wait, status code) for debugging and dashboard auditability.
