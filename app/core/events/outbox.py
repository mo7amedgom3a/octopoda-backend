"""Transactional outbox: one writer, one relay, one cleanup.

A state change and its event are written in the **same transaction** (``write``), so a rollback
leaves neither. The relay claims unpublished rows with ``FOR UPDATE SKIP LOCKED``, publishes them to
Redis, then marks them published — publish-then-mark gives at-least-once delivery: a crash between
the two re-publishes, and consumers dedupe by event ``id`` (08 §4.5).

Nothing here knows about architectures, graphs or modules: it moves rows.
"""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row
from app.core.events.models import OutboxEvent, OutboxEventRow
from app.shared.clock import utcnow

#: How long a published row stays for audit/replay before the cleanup job removes it.
RETENTION_DAYS = 7


async def write(session: AsyncSession, event: OutboxEvent) -> OutboxEvent:
    """Insert the event row and flush it inside the caller's transaction."""
    session.add(to_row(event, OutboxEventRow))
    await session.flush()
    return event


async def write_many(session: AsyncSession, events: Sequence[OutboxEvent]) -> None:
    if not events:
        return
    session.add_all([to_row(event, OutboxEventRow) for event in events])
    await session.flush()


async def claim_batch(session: AsyncSession, *, limit: int = 100) -> list[OutboxEvent]:
    """Lock the oldest unpublished rows so two relays never publish the same batch."""
    stmt = (
        sa.select(OutboxEventRow)
        .where(OutboxEventRow.published_at.is_(None))
        .order_by(OutboxEventRow.occurred_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    rows = (await session.scalars(stmt)).all()
    return [to_entity(OutboxEvent, row) for row in rows]


async def mark_published(session: AsyncSession, event_id: UUID, *, at: datetime | None = None) -> None:
    await session.execute(
        sa.update(OutboxEventRow)
        .where(OutboxEventRow.id == event_id)
        .values(published_at=at or utcnow(), last_error=None)
    )


async def mark_failed(session: AsyncSession, event_id: UUID, error: str) -> None:
    """Count the attempt and keep the row unpublished so the next tick retries it."""
    await session.execute(
        sa.update(OutboxEventRow)
        .where(OutboxEventRow.id == event_id)
        .values(attempts=OutboxEventRow.attempts + 1, last_error=error[:2000])
    )


async def purge_published(session: AsyncSession, *, before: datetime) -> int:
    result = await session.execute(
        sa.delete(OutboxEventRow).where(
            OutboxEventRow.published_at.is_not(None),
            OutboxEventRow.published_at < before,
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)


__all__ = [
    "RETENTION_DAYS",
    "claim_batch",
    "mark_failed",
    "mark_published",
    "purge_published",
    "write",
    "write_many",
]
