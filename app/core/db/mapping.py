"""Generic ORM <-> Pydantic mapping used by every module's ``infrastructure/mappers.py``.

- ``to_entity``: validate an ORM row into a Pydantic record (JSONB documents are parsed).
- ``to_values``: dump a Pydantic record into column values. JSONB/document fields are dumped in
  JSON mode with camelCase keys so they are storable; scalar columns keep Python types.
"""

from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase

from app.shared.entity import Record


def to_entity[R: Record](entity_cls: type[R], row: object) -> R:
    return entity_cls.model_validate(row, from_attributes=True)


def _json_columns(model_cls: type[DeclarativeBase]) -> set[str]:
    table = model_cls.__table__
    if not isinstance(table, sa.Table):
        raise TypeError(f"{model_cls.__name__} is not mapped to a Table")
    return {c.key for c in table.columns if isinstance(c.type, postgresql.JSONB)}


def to_values(record: BaseModel, model_cls: type[DeclarativeBase]) -> dict[str, Any]:
    json_cols = _json_columns(model_cls)
    values = record.model_dump(mode="python", exclude=json_cols)
    if json_cols:
        values.update(record.model_dump(mode="json", by_alias=True, include=json_cols))
    return values


def to_row[M: DeclarativeBase](record: BaseModel, model_cls: type[M]) -> M:
    return model_cls(**to_values(record, model_cls))
