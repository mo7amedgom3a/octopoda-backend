"""A fixed-minute webhook budget, per installation.

GitHub retries a delivery up to a few times and a busy repository can burst; the limiter protects
the database and the sandbox queue, not GitHub. The in-process window is the fallback; the Redis
implementation in ``adapters/rate_limit.py`` shares the budget between API replicas.
"""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Protocol

WINDOW_SECONDS = 60
MAX_TRACKED_KEYS = 10_000


class RateLimiter(Protocol):
    async def retry_after(self, key: str, limit: int) -> int | None:
        """Seconds until the caller may retry, or ``None`` when the call is allowed."""
        ...


class MemoryWebhookLimiter:
    """Per-process fixed window. Good enough for one worker and for tests."""

    def __init__(self) -> None:
        self._windows: dict[tuple[int, str], int] = defaultdict(int)

    async def retry_after(self, key: str, limit: int) -> int | None:
        now = int(time.time())
        bucket = now // WINDOW_SECONDS
        if len(self._windows) > MAX_TRACKED_KEYS:  # a long-lived process must not grow without bound
            self._windows = {k: v for k, v in self._windows.items() if k[0] >= bucket - 1}
        self._windows[(bucket, key)] += 1
        count = self._windows[(bucket, key)]
        if count > limit:
            return max(1, WINDOW_SECONDS - (now % WINDOW_SECONDS))
        return None


__all__ = ["MAX_TRACKED_KEYS", "WINDOW_SECONDS", "MemoryWebhookLimiter", "RateLimiter"]
