"""Pydantic bases for persisted records and the JSONB documents they carry.

- ``Record``: a row-shaped domain object (no single ``id``; e.g. composite keys).
- ``Entity``: a ``Record`` identified by a UUIDv7 ``id``.
- ``Document``: a JSONB document stored inside a column. Stored with camelCase keys
  (the API contract casing) and read back by alias or field name.

All are plain data + validation. Business rules live in application/domain services.
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.shared.ids import new_id


class Record(BaseModel):
    model_config = ConfigDict(
        from_attributes=True,
        validate_assignment=True,
        extra="forbid",
        use_enum_values=False,
    )


class Entity(Record):
    id: UUID = Field(default_factory=new_id)


class Document(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
        extra="allow",  # unknown keys are preserved, never dropped (invariant I10)
    )
