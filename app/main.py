"""
app/main.py — FastAPI application factory.

Concept: Application lifespan
──────────────────────────────
FastAPI (since 0.95) uses an async context manager for startup/shutdown logic.
This replaces the older @app.on_event("startup") pattern.

Order of startup:
  1. Logging configured
  2. Redis pool connected + pinged
  3. (Alembic runs migrations separately via CLI — not at startup)

On shutdown:
  1. Redis pool closed cleanly
"""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.exceptions import IntegrationHubError
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.core.redis_client import close_redis, get_redis, init_redis
from app.database import get_db

# Routers (we add stubs now; real implementations come in later stages)
from app.routers import auth, integrations, requests as req_router, transforms, webhooks, monitor

settings = get_settings()
logger = get_logger(__name__)


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage startup and shutdown resources."""
    configure_logging()
    logger.info(
        "starting_up",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.ENVIRONMENT,
    )

    await init_redis()
    logger.info("redis_connected", url=settings.REDIS_URL)

    yield  # ← app is running here

    logger.info("shutting_down")
    await close_redis()


# ── App factory ───────────────────────────────────────────────────────────────

def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description=(
            "IntegrationHub — A centralised API integration platform.\n\n"
            "Connects external services, manages OAuth tokens, executes API "
            "requests, processes webhooks, and monitors integration health."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    # ── CORS & Request Context Middleware ─────────────────────────────────────
    origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestContextMiddleware)

    # ── Global exception handler ──────────────────────────────────────────────
    @app.exception_handler(IntegrationHubError)
    async def hub_exception_handler(
        request: Request, exc: IntegrationHubError
    ) -> JSONResponse:
        logger.warning(
            "handled_error",
            error_type=type(exc).__name__,
            detail=exc.detail,
            path=request.url.path,
            method=request.method,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "error_type": type(exc).__name__},
        )

    # ── Health & Readiness probes ─────────────────────────────────────────────
    @app.get("/health", tags=["Health"], summary="Liveness probe")
    async def health() -> dict:
        return {
            "status": "ok",
            "app": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "environment": settings.ENVIRONMENT,
        }

    @app.get("/health/ready", tags=["Health"], summary="Readiness probe")
    async def readiness(db: AsyncSession = Depends(get_db)) -> JSONResponse:
        db_ok = False
        redis_ok = False
        try:
            await db.execute(text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False

        try:
            r = get_redis()
            await r.ping()
            redis_ok = True
        except Exception:
            redis_ok = False

        status_code = 200 if db_ok else 503
        return JSONResponse(
            status_code=status_code,
            content={
                "status": "ready" if db_ok else "degraded",
                "database": "connected" if db_ok else "unavailable",
                "redis": "connected" if redis_ok else "unavailable",
            },
        )

    # ── Routers ───────────────────────────────────────────────────────────────
    prefix = settings.API_V1_PREFIX
    app.include_router(auth.router,         prefix=prefix, tags=["Authentication"])
    app.include_router(integrations.router, prefix=prefix, tags=["Integrations"])
    app.include_router(req_router.router,   prefix=prefix, tags=["API Requests"])
    app.include_router(transforms.router,   prefix=prefix, tags=["Data Transformation"])
    app.include_router(webhooks.router,     prefix=prefix, tags=["Webhooks"])
    app.include_router(monitor.router,      prefix=prefix, tags=["Monitoring"])

    # ── Dashboard UI ──────────────────────────────────────────────────────────
    dashboard_dir = Path(__file__).resolve().parent.parent / "dashboard"
    static_dir = dashboard_dir / "static"
    if static_dir.exists():
        app.mount("/dashboard/static", StaticFiles(directory=str(static_dir)), name="dashboard-static")

    @app.get("/", include_in_schema=False)
    async def root_redirect() -> RedirectResponse:
        return RedirectResponse(url="/dashboard")

    @app.get("/dashboard", tags=["Dashboard"], summary="Serve IntegrationHub Dashboard UI")
    async def serve_dashboard() -> FileResponse:
        return FileResponse(str(dashboard_dir / "index.html"))

    return app


app = create_app()
