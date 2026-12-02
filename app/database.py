"""
app/database.py — Async SQLAlchemy engine, session factory, and base model.

Design decisions
────────────────
• We use the async engine (asyncpg driver) so database I/O never blocks the
  event loop — critical for a service that fires many concurrent API calls.
• Each request gets its own AsyncSession via the get_db() dependency.
• The session is committed if the route handler returns successfully, and
  rolled back automatically on exception — no manual try/finally needed.
"""
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from app.config import get_settings
from app.models.base import Base  # noqa: F401 — re-exported for convenience

settings = get_settings()

# ── Engine ────────────────────────────────────────────────────────────────────

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,          # logs SQL queries in development
    pool_size=10,
    max_overflow=20,
    pool_pre_ping=True,           # test connection health before use
)

# ── Session factory ───────────────────────────────────────────────────────────

AsyncSessionFactory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,       # allow reading attrs after commit
    autoflush=False,
    autocommit=False,
)


# ── FastAPI dependency ─────────────────────────────────────────────────────────

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Yield an async DB session per request.

    Usage in a router:
        @router.get("/items")
        async def list_items(db: AsyncSession = Depends(get_db)):
            ...
    """
    async with AsyncSessionFactory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
