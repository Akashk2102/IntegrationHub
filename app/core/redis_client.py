"""
app/core/redis_client.py — Async Redis connection pool.

We use a single module-level client so the pool is shared across all
request handlers.  The pool is created once at startup and closed on shutdown.
"""
from typing import AsyncGenerator

import redis.asyncio as aioredis

from app.config import get_settings

settings = get_settings()

# ── Module-level client (pool) ────────────────────────────────────────────────

_redis_client: aioredis.Redis | None = None


async def init_redis() -> None:
    """Create the connection pool.  Call from app lifespan."""
    global _redis_client
    _redis_client = aioredis.from_url(
        settings.REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        max_connections=20,
    )
    # Ping to verify connectivity at startup
    await _redis_client.ping()


async def close_redis() -> None:
    """Close the pool.  Call from app lifespan shutdown."""
    global _redis_client
    if _redis_client:
        await _redis_client.aclose()
        _redis_client = None


def get_redis() -> aioredis.Redis:
    """Return the shared Redis client.  Raises if not initialised."""
    if _redis_client is None:
        raise RuntimeError("Redis client not initialised — call init_redis() first.")
    return _redis_client


# ── FastAPI dependency ─────────────────────────────────────────────────────────

async def redis_dependency() -> AsyncGenerator[aioredis.Redis, None]:
    """FastAPI dependency that yields the shared Redis client."""
    yield get_redis()
