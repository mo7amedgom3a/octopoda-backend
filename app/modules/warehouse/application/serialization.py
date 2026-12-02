"""Public-id rendering for change-set ops.

The database stores real UUIDs; the API and the outbox speak ``cmp_…``/``edg_…`` (``app.core.ids``).
``tempId`` values are client-chosen strings and pass through untouched, which is what lets the
canvas resolve them against ``idMap``.
"""

import re
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.core.ids import IdPrefix, decode, encode
from app.modules.warehouse.domain.change_set.ops import (
    ChangeOp,
    ComponentAdd,
    ComponentRemove,
    ComponentReparent,
    ComponentRetype,
    ComponentUpdate,
    EdgeAdd,
    EdgeRemove,
    EdgeUpdate,
)


def public_ops(ops: Sequence[ChangeOp]) -> list[dict[str, Any]]:
    return [_public_op(op) for op in ops]


def public_id(prefix: IdPrefix, value: UUID | None) -> str | None:
    return None if value is None else encode(prefix, value)


def _public_op(op: ChangeOp) -> dict[str, Any]:
    data = op.model_dump(mode="json", by_alias=True)
    if isinstance(op, ComponentAdd):
        data["component"]["id"] = _encode(data["component"].get("id"), IdPrefix.COMPONENT)
        data["component"]["parentId"] = _encode(data["component"].get("parentId"), IdPrefix.COMPONENT)
    elif isinstance(op, EdgeAdd):
        data["edge"]["id"] = _encode(data["edge"].get("id"), IdPrefix.EDGE)
        data["edge"]["fromId"] = _encode(data["edge"].get("fromId"), IdPrefix.COMPONENT)
        data["edge"]["toId"] = _encode(data["edge"].get("toId"), IdPrefix.COMPONENT)
    elif isinstance(op, ComponentUpdate | ComponentReparent | ComponentRetype | ComponentRemove):
        data["targetId"] = _encode(data["targetId"], IdPrefix.COMPONENT)
    elif isinstance(op, EdgeUpdate | EdgeRemove):
        data["targetId"] = _encode(data["targetId"], IdPrefix.EDGE)
    return data


def _encode(value: str | None, prefix: IdPrefix) -> str | None:
    """Encode a raw UUID string; anything else (a ``tempId``) is already public."""
    if value is None:
        return None
    try:
        return encode(prefix, UUID(value))
    except ValueError:
        return value


_PUBLIC_ID = re.compile(r"^(cmp|edg|evd|cs|prp)_([0-9A-Z]{26})$")


def decode_public_ids(value: Any) -> Any:
    """Rewrite ``cmp_…``/``edg_…`` strings to UUIDs, recursively.

    The port hands out UUIDs, but an agent or importer that copied an id from the HTTP API will
    send the public form. Accepting both is cheaper than explaining the difference twice.
    """
    if isinstance(value, str):
        match = _PUBLIC_ID.match(value)
        return decode(value, IdPrefix(match.group(1))) if match is not None else value
    if isinstance(value, dict):
        return {key: decode_public_ids(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_public_ids(item) for item in value]
    return value
