"""Redis client for caching and pub/sub."""

from redis.asyncio import Redis

from app.core.config import Settings

_redis: Redis | None = None


def init_redis(settings: Settings) -> Redis:
    global _redis
    _redis = Redis.from_url(settings.redis_url, decode_responses=True)
    return _redis


def get_redis() -> Redis:
    if _redis is None:
        raise RuntimeError("Redis is not initialized")
    return _redis


async def close_redis() -> None:
    if _redis is not None:
        await _redis.aclose()
