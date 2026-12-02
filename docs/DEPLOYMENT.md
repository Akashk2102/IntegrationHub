# Production Deployment Guide

## 1. Secrets & Environment Hardening

Generate strong cryptographic keys before deploying:

```bash
# JWT Signing Secret (256-bit hex)
python -c "import secrets; print(secrets.token_hex(32))"

# Fernet Credential Encryption Key (32 url-safe base64 bytes)
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Required production environment variables:
- `ENVIRONMENT=production` (switches `structlog` to machine-parseable JSON output)
- `DEBUG=false`
- `SECRET_KEY` — unique random 32+ byte secret
- `CREDENTIAL_ENCRYPTION_KEY` — stored in your secrets manager (AWS Secrets Manager, GCP Secret Manager, Vault), never in Git or the database
- `DATABASE_URL` — `postgresql+asyncpg://...` with TLS enabled in managed PostgreSQL
- `REDIS_URL` — `redis://...` or `rediss://...` with ACL password
- `CORS_ORIGINS` — exact frontend origins (never `*` with credentials)
- `OAUTH_REDIRECT_BASE_URL` — `https://api.yourdomain.com/api/v1/integrations/oauth/callback`

---

## 2. Docker Compose Deployment

```bash
# Build and launch PostgreSQL, Redis, and IntegrationHub API
docker compose -f docker/docker-compose.yml up -d --build

# Check readiness probe
curl -f http://localhost:8000/health/ready
```

For production overrides:
- Remove `--reload` and the local source bind-mount from `docker-compose.yml`.
- Run multiple Uvicorn/Gunicorn workers behind Nginx, Envoy, or a cloud load balancer (`uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4`).
- Terminate TLS at the ingress/reverse proxy so OAuth callbacks and webhook receivers require HTTPS.

---

## 3. Database Migrations (Alembic)

```bash
# Apply all migrations
alembic upgrade head

# Generate a new migration after model edits
alembic revision --autogenerate -m "describe_change"
```

---

## 4. Credential Key Rotation

To rotate `CREDENTIAL_ENCRYPTION_KEY` without breaking existing stored credentials:
1. Temporarily wrap `Fernet` keys in `cryptography.fernet.MultiFernet([Fernet(new_key), Fernet(old_key)])`.
2. Re-encrypt all rows in `credentials.encrypted_value` and `integrations.webhook_secret`.
3. Remove `old_key` once migration completes.

---

## 5. Health Checks & Monitoring

- **Liveness**: `GET /health` → `200 OK`
- **Readiness**: `GET /health/ready` → `200 OK` when DB is reachable (includes Redis status), `503` when DB is degraded.
- **Correlation**: Forward `X-Request-ID` from your ingress/API gateway; `RequestContextMiddleware` binds it to every structured log line.
