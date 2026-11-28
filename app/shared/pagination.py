"""Cursor pagination primitives: ``(created_at, id)`` keyset order with opaque string cursors.

A list endpoint orders by ``(created_at DESC, id DESC)`` and pages with a cursor of the shape
``"<unix_micros>:<public id>"``. Microseconds keep rows created in the same millisecond
distinguishable; the public id keeps the cursor meaningless to anyone who was not handed one.

Each module keeps its own typed page DTO (``ProjectPage``, ``ArchitecturePage``, …); this file only
converts and bounds keys.
"""

import calendar
from datetime import UTC, datetime, timedelta
from uuid import UUID

DEFAULT_LIMIT = 50
MAX_LIMIT = 100

#: Ordering key of the last row of a page: ``(created_at, id)``.
CursorKey = tuple[datetime, UUID]

_MICROS_PER_SECOND = 1_000_000
_SEPARATOR = ":"


def clamp_limit(limit: int | None, *, default: int = DEFAULT_LIMIT, maximum: int = MAX_LIMIT) -> int:
    """Bound a client-supplied page size; ``None`` means the default."""
    if limit is None:
        return default
    return max(1, min(limit, maximum))


def encode_cursor(created_at: datetime, public_id: str) -> str:
    """Encode the last row's ordering key as ``"<unix_micros>:<public id>"``.

    A naive ``created_at`` is treated as UTC. Microseconds are computed with integer arithmetic so
    the round-trip is exact (float timestamps lose precision).
    """
    moment = created_at if created_at.tzinfo is not None else created_at.replace(tzinfo=UTC)
    utc = moment.astimezone(UTC)
    micros = calendar.timegm(utc.utctimetuple()) * _MICROS_PER_SECOND + utc.microsecond
    return f"{micros}{_SEPARATOR}{public_id}"


def decode_cursor(raw: str) -> tuple[datetime, str]:
    """Split a cursor into ``(created_at, public id)``; raise ``ValueError`` when it is malformed."""
    micros_text, separator, public_id = raw.partition(_SEPARATOR)
    if not separator or not public_id or not micros_text.isdigit():
        raise ValueError(f"Malformed cursor: {raw!r}")
    seconds, micros = divmod(int(micros_text), _MICROS_PER_SECOND)
    try:
        moment = datetime.fromtimestamp(seconds, tz=UTC) + timedelta(microseconds=micros)
    except (OverflowError, OSError, ValueError) as exc:  # absurd timestamps from a tampered cursor
        raise ValueError(f"Malformed cursor: {raw!r}") from exc
    return moment, public_id
