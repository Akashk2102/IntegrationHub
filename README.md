# IntegrationHub

> A production-grade, reusable API integration platform built with Python, FastAPI, PostgreSQL, and Redis.

---

## What it does

IntegrationHub lets businesses connect to any third-party API through one centralised service:

- 🔐 **OAuth 2.0** — connect services like GitHub, Stripe, and Slack without handling raw tokens in client apps
- 🔑 **API key management** — store credentials encrypted at rest using Fernet symmetric encryption
- 📡 **API request execution** — send requests to external services with timeout, retry, and rate-limit handling
- 🔄 **Data transformation** — map and reshape request/response payloads between formats
- 📬 **Webhook ingestion** — receive, verify (HMAC), deduplicate, and route webhook events
- 📊 **Monitoring dashboard** — view request history, error rates, retry logs, and integration health

---

## Technology stack

| Layer | Technology |
|-------|-----------|
| Framework | FastAPI (async) |
| Language | Python 3.11 |
| Database | PostgreSQL 16 (async via asyncpg) |
| Cache / coordination | Redis 7 |
| ORM | SQLAlchemy 2.x (async) |
| Migrations | Alembic |
| HTTP client | httpx (async) |
| Encryption | cryptography (Fernet) |
| Tokens | python-jose (JWT) |
| Retry | tenacity |
| Logging | structlog (JSON) |
| Testing | pytest + pytest-asyncio |
| Containers | Docker + Docker Compose |

---

## Quick start (local development)

### 1. Prerequisites

- Python 3.11+
- Docker Desktop

### 2. Clone and set up environment

```bash
git clone https://github.com/your-org/integrationhub.git
cd integrationhub

python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt -r requirements-dev.txt
```

### 3. Configure environment variables

```bash
cp .env.example .env
# Edit .env — set SECRET_KEY and CREDENTIAL_ENCRYPTION_KEY at minimum
```

Generate secure values:

```bash
# SECRET_KEY
python -c "import secrets; print(secrets.token_hex(32))"

# CREDENTIAL_ENCRYPTION_KEY
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 4. Start infrastructure (PostgreSQL + Redis)

```bash
docker compose -f docker/docker-compose.yml up postgres redis -d
```

### 5. Run database migrations

```bash
alembic upgrade head
```

### 6. Start the API server

```bash
uvicorn app.main:app --reload
```

API docs: http://localhost:8000/docs  
Dashboard UI: http://localhost:8000/dashboard

### 7. Run tests

```bash
pytest tests/unit/ tests/integration/ -v
```

---

## Documentation & Guides

- [Architecture & Lifecycle Guide](docs/ARCHITECTURE.md)
- [API & Webhook Reference](docs/API_AND_WEBHOOKS.md)
- [Sample Integrations Walkthrough](docs/SAMPLE_INTEGRATIONS.md)
- [Production Deployment Guide](docs/DEPLOYMENT.md)
- [Interview Questions & Answers](docs/INTERVIEW_QUESTIONS.md)

---

## Project structure

```
integrationhub/
├── app/
│   ├── main.py          # FastAPI app factory + lifespan
│   ├── config.py        # Settings (pydantic-settings)
│   ├── database.py      # Async SQLAlchemy engine + session
│   ├── models/          # ORM models
│   ├── schemas/         # Pydantic request/response schemas
│   ├── routers/         # FastAPI route handlers
│   ├── services/        # Business logic
│   ├── connectors/      # Per-service integration adapters
│   └── core/            # Security, logging, Redis, exceptions
├── alembic/             # Database migrations
├── tests/               # Unit and integration tests
├── dashboard/           # HTML/JS monitoring dashboard
├── docker/              # Dockerfile + docker-compose.yml
├── requirements.txt
└── .env.example
```

---

## Build stages

| Stage | Module | Status |
|-------|--------|--------|
| 1 | Python + FastAPI Setup | ✅ Complete |
| 2 | Database Design | ✅ Complete |
| 3 | User Authentication | ✅ Complete |
| 4 | Integration Configuration | ✅ Complete |
| 5 | OAuth 2.0 | ✅ Complete |
| 6 | External API Requests | ✅ Complete |
| 7 | Data Transformation | ✅ Complete |
| 8 | Webhook Handling | ✅ Complete |
| 9 | Retry & Idempotency | ✅ Complete |
| 10 | Monitoring & Logs | ✅ Complete |
| 11 | Dashboard | ✅ Complete |
| 12 | Testing & Deployment | ✅ Complete |

---

## Security notes

- Never commit `.env` to version control
- Rotate `CREDENTIAL_ENCRYPTION_KEY` using Fernet's `MultiFernet` for zero-downtime key rotation
- JWT tokens are short-lived (30 min); use refresh tokens to obtain new ones
- API secrets are always stored encrypted; plaintext is never logged or returned to clients

---

## License

MIT
