"""Pydantic request/response schemas for versions (API contract, exported to OpenAPI)."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.modules.versions.domain.value_objects import VersionStatus


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ApiInput(ApiModel):
    model_config = ConfigDict(extra="forbid")


class ActorOut(ApiModel):
    type: str
    id: str
    name: str | None = None
    client: str | None = None


class VersionOut(ApiModel):
    id: str
    architecture_id: str
    seq: int
    label: str
    parent_version_id: str | None = None
    change_set_id: str | None = None
    graph_revision: int
    status: VersionStatus
    message: str
    graph_hash: str
    created_by: ActorOut
    created_at: datetime
    #: The git commit this version came from or was pushed as (two-way sync), when linked.
    source_commit: str | None = None


class VersionPageOut(ApiModel):
    data: list[VersionOut]
    next_cursor: str | None = None


class RevisionOut(ApiModel):
    id: str
    document: dict[str, Any]


class VersionGraphOut(ApiModel):
    version: VersionOut
    components: list[RevisionOut]
    connections: list[RevisionOut]


class ManifestDiffOut(ApiModel):
    added: list[str]
    changed: list[str]
    removed: list[str]


class DiffOut(ApiModel):
    from_seq: int
    to_seq: int
    components: ManifestDiffOut
    connections: ManifestDiffOut


class RestoreIn(ApiInput):
    title: str | None = Field(default=None, max_length=200)


class RestoreOut(ApiModel):
    proposal_id: str
    change_set_id: str
    ops: int
