"""The wire envelope every realtime consumer sees (08 §8.2).

Shape: ``{id, type, ts, architectureId, revision, payload}``.

Ids are public (``evt_…``, ``arc_…``) and timestamps are ISO-8601 UTC, so the browser, the CLI and an
adapter all parse the same document.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.events.models import OutboxEvent
from app.core.ids import IdPrefix, encode


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    id: str
    type: str
    ts: str
    architecture_id: str | None
    revision: int | None
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "ts": self.ts,
            "architectureId": self.architecture_id,
            "revision": self.revision,
            "payload": self.payload,
        }


def envelope(event: OutboxEvent, *, occurred_at: datetime | None = None) -> EventEnvelope:
    """Render one outbox row. Consumers dedupe on ``id``; ordering is the server's revision."""
    moment = occurred_at or event.occurred_at
    return EventEnvelope(
        id=encode(IdPrefix.EVENT, event.id),
        type=event.event_type,
        ts=moment.isoformat().replace("+00:00", "Z"),
        architecture_id=(
            encode(IdPrefix.ARCHITECTURE, event.architecture_id)
            if event.architecture_id is not None
            else None
        ),
        revision=event.revision,
        payload=event.payload,
    )
