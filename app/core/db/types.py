"""Column types and index helpers shared by every module's ORM models.

Rules (see docs/data-model.md): the database stores data only. No foreign keys, CHECK
constraints, triggers, functions or server defaults. Enums are plain text columns; values are
validated by Python enums/Pydantic. Uniqueness that concurrency depends on uses UNIQUE indexes.
"""

from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

__all__ = ["JSONB", "TEXT_ARRAY", "UUID_ARRAY", "Vector", "index", "str_enum"]

JSONB = postgresql.JSONB(none_as_null=True)
TEXT_ARRAY = postgresql.ARRAY(sa.Text())
UUID_ARRAY = postgresql.ARRAY(sa.Uuid())

_MAX_IDENTIFIER = 63


def str_enum(enum_cls: type[StrEnum], length: int = 32) -> sa.Enum:
    """A text column holding a Python StrEnum value. No native enum type, no CHECK constraint."""
    return sa.Enum(
        enum_cls,
        native_enum=False,
        create_constraint=False,
        length=length,
        values_callable=lambda members: [m.value for m in members],
        validate_strings=True,
    )


def index(table: str, *columns: str, unique: bool = False, **kwargs: Any) -> sa.Index:
    """Named index for use inside ``__table_args__`` (``uq_``/``ix_`` + table + columns)."""
    prefix = "uq" if unique else "ix"
    name = f"{prefix}_{table}_{'_'.join(columns)}"
    if len(name) > _MAX_IDENTIFIER:
        name = name[:_MAX_IDENTIFIER]
    return sa.Index(name, *columns, unique=unique, **kwargs)
