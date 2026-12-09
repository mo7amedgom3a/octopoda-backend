"""Redis-backed MCP rate limiting, with the in-process window as a fallback if Redis is down."""

from __future__ import annotations

import time

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.modules.mcp.application.rate_limit import RateLimiter

KEY_TTL_SECONDS = 120


class RedisRateLimiter:
    """A fixed minute bucket in Redis, shared by every API replica.

    A replica-local limiter would let a caller use the budget once per worker; tool calls are
    cheap, but they write audit rows and change-set proposals, so the budget is shared.
    """

    def __init__(self, redis: Redis, fallback: RateLimiter) -> None:
        self._redis = redis
        self._fallback = fallback

    async def retry_after(self, key: str, limit: int) -> int | None:
        now = int(time.time())
        bucket = now // 60
        redis_key = f"mcp:rl:{bucket}:{key}"
        try:
            pipeline = self._redis.pipeline()
            pipeline.incr(redis_key)
            pipeline.expire(redis_key, KEY_TTL_SECONDS)
            count, _ = await pipeline.execute()
        except RedisError:
            return await self._fallback.retry_after(key, limit)
        if int(count) > limit:
            return max(1, 60 - (now % 60))
        return None


__all__ = ["RedisRateLimiter"]
