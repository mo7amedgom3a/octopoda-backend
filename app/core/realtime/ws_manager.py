"""WebSocket fan-out: one Redis listener per subscribed architecture.

The hub owns no authentication (the ticket did that) and no graph knowledge (the events are opaque
JSON). It exists to turn one Redis message into N local socket writes.
"""

import asyncio
from collections import defaultdict
from typing import Any, Protocol
from uuid import UUID

from redis.asyncio import Redis

from app.core.events.bus import channel_for
from app.core.logging import get_logger

log = get_logger(__name__)


class Session(Protocol):
    async def send_text(self, text: str) -> None: ...


class RealtimeHub:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._sessions: dict[UUID, set[Session]] = defaultdict(set)
        self._listeners: dict[UUID, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, architecture_id: UUID, session: Session) -> None:
        async with self._lock:
            self._sessions[architecture_id].add(session)
            if architecture_id not in self._listeners:
                self._listeners[architecture_id] = asyncio.create_task(
                    self._listen(architecture_id), name=f"ws:{architecture_id}"
                )

    async def unsubscribe(self, architecture_id: UUID, session: Session) -> None:
        async with self._lock:
            sessions = self._sessions.get(architecture_id)
            if sessions is None:
                return
            sessions.discard(session)
            if sessions:
                return
            del self._sessions[architecture_id]
            listener = self._listeners.pop(architecture_id, None)
        if listener is not None:
            listener.cancel()

    async def unsubscribe_all(self, session: Session) -> None:
        for architecture_id in [key for key, value in self._sessions.items() if session in value]:
            await self.unsubscribe(architecture_id, session)

    def local_subscriber_count(self, architecture_id: UUID) -> int:
        return len(self._sessions.get(architecture_id, ()))

    async def close(self) -> None:
        listeners = list(self._listeners.values())
        self._listeners.clear()
        self._sessions.clear()
        for listener in listeners:
            listener.cancel()

    async def _listen(self, architecture_id: UUID) -> None:
        channel = channel_for(architecture_id)
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(channel)
        try:
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                await self._broadcast(architecture_id, _text(message.get("data")))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a dead listener must not kill the app
            log.warning("ws.listener_failed", channel=channel, error=str(exc))
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()

    async def _broadcast(self, architecture_id: UUID, text: str) -> None:
        for session in list(self._sessions.get(architecture_id, ())):
            try:
                await session.send_text(text)
            except Exception:  # noqa: BLE001 - a closed socket is not an error for the others
                self._sessions.get(architecture_id, set()).discard(session)


def _text(data: Any) -> str:
    if isinstance(data, str):
        return data
    if isinstance(data, bytes | bytearray):
        return data.decode()
    return str(data)
