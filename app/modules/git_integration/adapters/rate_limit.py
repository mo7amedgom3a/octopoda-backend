"""Redis-backed webhook rate limiting, with the in-process window as a fallback if Redis is down."""

from __future__ import annotations

import time

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.modules.git_integration.application.rate_limit import RateLimiter

KEY_TTL_SECONDS = 120
WINDOW_SECONDS = 60


class RedisWebhookLimiter:
    """A fixed minute bucket in Redis, shared by every API replica."""

    def __init__(self, redis: Redis, fallback: RateLimiter) -> None:
        self._redis = redis
        self._fallback = fallback

    async def retry_after(self, key: str, limit: int) -> int | None:
        now = int(time.time())
        bucket = now // WINDOW_SECONDS
        redis_key = f"git:wh:{bucket}:{key}"
        try:
            pipeline = self._redis.pipeline()
            pipeline.incr(redis_key)
            pipeline.expire(redis_key, KEY_TTL_SECONDS)
            count, _ = await pipeline.execute()
        except RedisError:
            return await self._fallback.retry_after(key, limit)
        if int(count) > limit:
            return max(1, WINDOW_SECONDS - (now % WINDOW_SECONDS))
        return None


__all__ = ["RedisWebhookLimiter"]
