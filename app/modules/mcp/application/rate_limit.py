"""Per-caller rate limiting for MCP tool calls (in-process fallback used when Redis is absent)."""

from __future__ import annotations

import time
from collections import deque
from typing import Protocol

WINDOW_SECONDS = 60
#: Process-wide so a per-request service instance still shares one sliding window.
_WINDOWS: dict[str, deque[float]] = {}


class RateLimiter(Protocol):
    async def retry_after(self, key: str, limit: int) -> int | None:
        """``None`` when the call may proceed; seconds to wait when the caller is over budget."""
        ...


class MemoryRateLimiter:
    """A sliding one-minute window per caller (single process; the Redis adapter is authoritative)."""

    async def retry_after(self, key: str, limit: int) -> int | None:
        now = time.monotonic()
        window = _WINDOWS.setdefault(key, deque())
        while window and now - window[0] > WINDOW_SECONDS:
            window.popleft()
        if len(window) >= limit:
            return max(1, int(WINDOW_SECONDS - (now - window[0])))
        window.append(now)
        return None


__all__ = ["WINDOW_SECONDS", "MemoryRateLimiter", "RateLimiter"]
