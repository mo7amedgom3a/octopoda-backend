"""Rate-limit behaviour: the sliding local window and the Redis adapter's fallback."""

from __future__ import annotations

import uuid

from redis.exceptions import RedisError

from app.modules.mcp.adapters.rate_limit import RedisRateLimiter
from app.modules.mcp.application.rate_limit import MemoryRateLimiter


async def test_memory_limiter_allows_then_blocks() -> None:
    limiter = MemoryRateLimiter()
    key = f"test:{uuid.uuid4()}"
    assert await limiter.retry_after(key, 2) is None
    assert await limiter.retry_after(key, 2) is None
    retry_after = await limiter.retry_after(key, 2)
    assert retry_after is not None
    assert 1 <= retry_after <= 60


class _FakePipeline:
    def __init__(self, count: int) -> None:
        self._count = count

    def incr(self, key: str) -> _FakePipeline:
        return self

    def expire(self, key: str, ttl: int) -> _FakePipeline:
        return self

    async def execute(self) -> tuple[int, bool]:
        return self._count, True


class _FakeRedis:
    def __init__(self, counts: list[int]) -> None:
        self._counts = iter(counts)

    def pipeline(self) -> _FakePipeline:
        return _FakePipeline(next(self._counts))


class _BrokenRedis:
    def pipeline(self) -> _FakePipeline:
        raise RedisError("connection refused")


async def test_redis_limiter_counts_the_shared_budget() -> None:
    limiter = RedisRateLimiter(
        _FakeRedis(counts=[1, 3]),
        MemoryRateLimiter(),  # type: ignore[arg-type]
    )
    assert await limiter.retry_after("mcp:tl:tok_1", 2) is None
    retry_after = await limiter.retry_after("mcp:tl:tok_1", 2)
    assert retry_after is not None
    assert 1 <= retry_after <= 60


async def test_redis_limiter_falls_back_when_redis_is_down() -> None:
    limiter = RedisRateLimiter(_BrokenRedis(), MemoryRateLimiter())  # type: ignore[arg-type]
    key = f"mcp:tl:{uuid.uuid4()}"
    assert await limiter.retry_after(key, 1) is None
    assert await limiter.retry_after(key, 1) is not None
