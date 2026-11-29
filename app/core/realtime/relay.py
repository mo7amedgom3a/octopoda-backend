"""Outbox relay: rows → Redis → WebSocket.

At-least-once by construction: publish first, then mark published. A crash between the two
re-publishes the event, and consumers dedupe by the envelope ``id`` (08 §4.5).
"""

import asyncio
from datetime import timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache.redis import get_redis
from app.core.db.session import session_scope
from app.core.events import bus, outbox
from app.core.events.envelope import envelope
from app.core.logging import get_logger
from app.shared.clock import utcnow

log = get_logger(__name__)

DEFAULT_INTERVAL = 0.25
BATCH = 100
PURGE_INTERVAL = timedelta(hours=1)


async def relay_once(session: AsyncSession, redis: Redis, *, limit: int = BATCH) -> int:
    """Publish one batch and mark it; returns how many events left the outbox."""
    events = await outbox.claim_batch(session, limit=limit)
    published = 0
    for event in events:
        try:
            if event.architecture_id is not None:
                await bus.publish(redis, event.architecture_id, envelope(event))
            await outbox.mark_published(session, event.id)
            published += 1
        except Exception as exc:  # noqa: BLE001 - one bad row must not block the batch
            log.warning("outbox.publish_failed", event_id=str(event.id), error=str(exc))
            await outbox.mark_failed(session, event.id, str(exc))
    return published


async def run_relay(*, interval: float = DEFAULT_INTERVAL) -> None:
    """The lifespan task: tick every ``interval`` seconds until cancelled."""
    redis = get_redis()
    last_purge = utcnow()
    while True:
        try:
            async with session_scope() as session:
                count = await relay_once(session, redis)
                if count:
                    log.info("outbox.published", count=count)
                if utcnow() - last_purge >= PURGE_INTERVAL:
                    removed = await outbox.purge_published(
                        session, before=utcnow() - timedelta(days=outbox.RETENTION_DAYS)
                    )
                    if removed:
                        log.info("outbox.purged", removed=removed)
                    last_purge = utcnow()
                await session.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the relay must survive a database blip
            log.warning("outbox.relay_failed", error=str(exc))
        await asyncio.sleep(interval)
