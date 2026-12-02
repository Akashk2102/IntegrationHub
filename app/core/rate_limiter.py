"""
app/core/rate_limiter.py — Redis-backed Fixed-Window Rate Limiter.

Concepts taught:
• Fixed-Window Counter via Redis INCR + EXPIRE:
  Each window bucket is keyed by `ratelimit:{scope}:{window_id}`.
  Atomic INCR increments the counter; on first hit (count == 1), EXPIRE sets TTL.
• Graceful Fallback:
  If Redis is unavailable (e.g. unit tests), falls back to an in-memory counter
  so rate-limit enforcement remains testable and consistent.
"""
import time
from collections import defaultdict

from app.config import get_settings
from app.core.exceptions import RateLimitError
from app.core.logging import get_logger
from app.core.redis_client import get_redis

logger = get_logger(__name__)
settings = get_settings()

# In-memory fallback: {bucket_key: (count, expires_at_epoch)}
_MEMORY_WINDOWS: dict[str, tuple[int, float]] = defaultdict(lambda: (0, 0.0))


class RateLimiter:
    """Per-integration outbound API rate limiter."""

    @staticmethod
    def _window_key(scope: str, window_seconds: int) -> tuple[str, int]:
        now = int(time.time())
        bucket = now // window_seconds
        reset_in = window_seconds - (now % window_seconds)
        return f"ratelimit:{scope}:{bucket}", reset_in

    async def check(
        self,
        scope: str,
        limit: int | None = None,
        window_seconds: int = 60,
    ) -> tuple[bool, int, int]:
        """
        Check and increment the rate-limit counter for *scope*.

        Returns:
            (allowed: bool, remaining: int, retry_after_seconds: int)
        """
        effective_limit = limit if limit is not None else settings.RATE_LIMIT_PER_MINUTE
        if effective_limit <= 0:
            return True, 0, 0

        key, reset_in = self._window_key(scope, window_seconds)

        try:
            r = get_redis()
            count = await r.incr(key)
            if count == 1:
                await r.expire(key, window_seconds)
            allowed = count <= effective_limit
            remaining = max(0, effective_limit - count)
            return allowed, remaining, (0 if allowed else reset_in)
        except Exception:
            # In-memory fallback
            now = time.time()
            count, expires_at = _MEMORY_WINDOWS.get(key, (0, 0.0))
            if now >= expires_at:
                count = 0
                expires_at = now + reset_in
            count += 1
            _MEMORY_WINDOWS[key] = (count, expires_at)
            allowed = count <= effective_limit
            remaining = max(0, effective_limit - count)
            return allowed, remaining, (0 if allowed else max(1, int(expires_at - now)))

    async def enforce(
        self,
        scope: str,
        limit: int | None = None,
        window_seconds: int = 60,
    ) -> int:
        """
        Enforce rate limit for *scope*.
        Returns remaining quota or raises RateLimitError if exceeded.
        """
        allowed, remaining, retry_after = await self.check(
            scope=scope, limit=limit, window_seconds=window_seconds
        )
        if not allowed:
            logger.warning(
                "rate_limit_exceeded",
                scope=scope,
                limit=limit or settings.RATE_LIMIT_PER_MINUTE,
                retry_after_seconds=retry_after,
            )
            raise RateLimitError(
                f"Rate limit exceeded for '{scope}'. Retry after {retry_after}s."
            )
        return remaining

    @staticmethod
    def clear_memory_limits() -> None:
        """Reset in-memory rate-limit counters (intended for unit test isolation)."""
        _MEMORY_WINDOWS.clear()
