"""Data transfer objects for the terraform module (import first, export later)."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from app.modules.terraform.domain.value_objects import Coverage, UnmappedResource


@dataclass(frozen=True, slots=True)
class Redaction:
    """One replaced value; never carries the secret itself."""

    kind: str  # 'secret' | 'account_id'
    address: str | None  # resource address, when the value lived under a resource change
    path: str  # dotted attribute path ('password', 'vpc_config.security_group_ids')


@dataclass(frozen=True, slots=True)
class SanitizedPlan:
    document: dict[str, Any]
    redactions: tuple[Redaction, ...]
    #: address -> dotted attribute paths whose value was replaced by the ``***`` sentinel.
    redacted: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Set when a credential pattern survives sanitization: the job is quarantined, not stored.
    leak: str | None = None

    @property
    def count(self) -> int:
        return len(self.redactions)


@dataclass(frozen=True, slots=True)
class MappedComponent:
    temp_id: str
    address: str
    type_key: str
    kind: str
    handle: str
    overrides: dict[str, Any]
    tags: dict[str, str]
    parent_address: str | None
    owner_address: str | None
    source_refs: list[dict[str, Any]]
    extensions: dict[str, Any]
    redacted: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MappedEdge:
    temp_id: str
    from_address: str
    to_address: str
    intent: str
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ImportPlan:
    """The pure result of mapping a plan document: ops plus the report."""

    components: list[MappedComponent]
    edges: list[MappedEdge]
    coverage: Coverage
    unmapped: list[UnmappedResource]
    ops: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class ImportJobView:
    id: UUID
    architecture_id: UUID
    project_id: UUID
    status: str
    coverage: Coverage
    unmapped: list[UnmappedResource]
    redaction_count: int
    change_set_id: UUID | None
    proposal_id: UUID | None
    error: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class JobLogEntry:
    at: datetime
    event_type: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class JobLogPage:
    data: list[JobLogEntry]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ImportJobPage:
    data: list[ImportJobView]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ExportJobView:
    id: UUID
    architecture_id: UUID
    version_id: UUID
    target: str
    status: str
    bundle_hash: str | None
    diagnostics: list[dict[str, Any]]
    download_url: str | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class ExportJobPage:
    data: list[ExportJobView]
    next_cursor: str | None
