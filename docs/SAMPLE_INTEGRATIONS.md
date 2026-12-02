# Sample Integrations Walkthrough

## 1. Authenticate with IntegrationHub

```bash
# Register
curl -s -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"dev@company.com","password":"StrongPassword123!","full_name":"Dev User"}'

# Login and capture token
TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"dev@company.com","password":"StrongPassword123!"}' | python -c "import sys,json; print(json.load(sys.stdin)['access_token'])")
```

---

## 2. Stripe — API Key + Data Transformation + Idempotency + Webhooks

### Create Integration

```bash
curl -s -X POST http://localhost:8000/api/v1/integrations \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "service_name": "stripe",
    "display_name": "Stripe Billing",
    "auth_type": "api_key",
    "api_key": "sk_test_your_stripe_key",
    "webhook_secret": "whsec_your_signing_secret",
    "config": {
      "rate_limit_per_minute": 30,
      "auto_retry": true,
      "max_retries": 3
    }
  }'
```

### Execute Transformed, Idempotent Request

Convert internal `total_usd: 25.0` into Stripe's `amount: 2500` cents on the way out, and normalize the response back to `amount_usd`:

```bash
curl -s -X POST http://localhost:8000/api/v1/requests \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "integration_id": "<STRIPE_INTEGRATION_ID>",
    "method": "POST",
    "path": "/v1/charges",
    "idempotency_key": "order-10042",
    "auto_retry": true,
    "body": {"total_usd": 25.0, "customer_email": "alice@corp.com"},
    "request_transform": {
      "rules": [
        {"source": "total_usd", "target": "amount", "transform": "dollars_to_cents"},
        {"source": "customer_email", "target": "receipt_email"}
      ]
    },
    "response_transform": {
      "rules": [
        {"source": "id", "target": "charge_id"},
        {"source": "amount", "target": "amount_usd", "transform": "cents_to_dollars"}
      ]
    }
  }'
```

---

## 3. GitHub — OAuth 2.0 Flow & Signed Webhooks

```bash
# 1. Create pending OAuth2 integration
curl -s -X POST http://localhost:8000/api/v1/integrations \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"service_name":"github","display_name":"GitHub Org","auth_type":"oauth2","webhook_secret":"gh_wh_secret"}'

# 2. Generate OAuth authorization URL
curl -s http://localhost:8000/api/v1/integrations/<GITHUB_INTEGRATION_ID>/oauth/authorize \
  -H "Authorization: Bearer $TOKEN"
```

Open the returned `authorization_url` in your browser. GitHub redirects back to `/api/v1/integrations/oauth/callback`, stores encrypted tokens, and flips the integration status to `active`.

---

## 4. Slack — Inbound Webhook Verification Test

```bash
BODY='{"event_id":"Ev01","type":"event_callback","event":{"type":"app_mention"}}'
TS=$(date +%s)
SIG="v0=$(printf "v0:%s:%s" "$TS" "$BODY" | openssl dgst -sha256 -hmac "slack_secret" -hex | awk '{print $2}')"

curl -s -X POST http://localhost:8000/api/v1/webhooks/slack/<SLACK_INTEGRATION_ID> \
  -H "Content-Type: application/json" \
  -H "X-Slack-Request-Timestamp: $TS" \
  -H "X-Slack-Signature: $SIG" \
  -d "$BODY"
```
