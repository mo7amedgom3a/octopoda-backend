"""Change-set envelope: the typed request and its canonical hash.

The hash is how replay detects key reuse with a different body (WH3): it is recomputed from the
stored row, so it must be stable across a JSONB round-trip — hence ``mode="json"``, camelCase
aliases, sorted keys and no whitespace.
"""

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field

from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.value_objects import ChangeOrigin, ChangeSource
from app.shared.entity import Document

#: Upper bound on one change set: a payload beyond this is rejected by schema (422).
MAX_OPS = 500


class ChangeSetRequest(Document):
    """The internal envelope. ``origin`` is server-derived (WH5), never taken from the body."""

    base_revision: int = Field(ge=0)
    source: ChangeSource
    ops: list[ChangeOp] = Field(min_length=1, max_length=MAX_OPS)
    origin: ChangeOrigin


def canonical_hash(
    *,
    base_revision: int,
    source: ChangeSource,
    origin: ChangeOrigin,
    ops: Sequence[ChangeOp],
) -> str:
    """sha256 over the semantic payload; identical inputs always give the same hex digest."""
    payload: dict[str, Any] = {
        "baseRevision": base_revision,
        "source": source,
        "origin": origin,
        "ops": list(ops),
    }
    blob = json.dumps(_jsonable(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _jsonable(value.model_dump(mode="json", by_alias=True))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    return value
