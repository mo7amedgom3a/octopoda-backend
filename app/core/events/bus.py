"""Redis pub/sub fan-out: the relay publishes, the WebSocket gateway subscribes.

One channel per architecture (``arch:{public id}``). Redis is the seam that lets the API scale out:
the relay and the sockets do not have to live in the same process.
"""

import json
from uuid import UUID

from redis.asyncio import Redis

from app.core.events.envelope import EventEnvelope
from app.core.ids import IdPrefix, encode

CHANNEL_PREFIX = "arch:"


def channel_for(architecture_id: UUID | str) -> str:
    """``arch:arc_…`` for either a UUID or an already-public id."""
    public = (
        architecture_id
        if isinstance(architecture_id, str)
        else encode(IdPrefix.ARCHITECTURE, architecture_id)
    )
    return f"{CHANNEL_PREFIX}{public}"


async def publish(redis: Redis, architecture_id: UUID | str, event: EventEnvelope) -> int:
    """Fan one envelope out to every subscriber of the architecture; returns receivers."""
    receivers = await redis.publish(channel_for(architecture_id), json.dumps(event.to_dict()))
    return int(receivers)
