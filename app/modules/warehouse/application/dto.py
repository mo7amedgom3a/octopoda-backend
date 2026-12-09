"""Data transfer objects returned by warehouse use cases.

Plain dataclasses over the domain entities: the API layer turns them into response schemas and
other modules only ever see :mod:`app.modules.warehouse.ports.inbound`.
"""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.modules.warehouse.domain.entities import (
    ChangeSet,
    Component,
    Conflict,
    Connection,
    Proposal,
    ProvenanceRecord,
)
from app.modules.warehouse.domain.value_objects import (
    ChangeSetStatus,
    Resolution,
    ValidationIssue,
    ValidationResult,
)


@dataclass(frozen=True, slots=True)
class ChangeScope:
    """Tenant facts for one architecture, resolved by the composition root (no projects import)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    archived: bool = False


@dataclass(frozen=True, slots=True)
class ApplyResult:
    """The outcome of a submit, in every case: applied, rejected, conflicted or stale.

    ``status`` decides the HTTP code at the edge; ``error_code``/``details`` carry the stable
    envelope payload. Nothing is raised for an expected rejection, because the change-set row must
    still be committed (WH6).
    """

    change_set: ChangeSet
    status: ChangeSetStatus
    revision: int | None = None
    component_ids: dict[str, UUID] = field(default_factory=dict)
    connection_ids: dict[str, UUID] = field(default_factory=dict)
    issues: tuple[ValidationIssue, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    error_code: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    version_id: UUID | None = None  # the version frozen by this apply (when versions are wired)

    @property
    def applied(self) -> bool:
        return self.status == ChangeSetStatus.APPLIED


@dataclass(frozen=True, slots=True)
class ValidationReport:
    ok: bool
    issues: tuple[ValidationIssue, ...]
    current_revision: int


@dataclass(frozen=True, slots=True)
class GraphView:
    architecture_id: UUID
    revision: int
    components: tuple[Component, ...]
    connections: tuple[Connection, ...]


@dataclass(frozen=True, slots=True)
class ComponentView:
    component: Component
    provenance: tuple[ProvenanceRecord, ...]


@dataclass(frozen=True, slots=True)
class ProposalView:
    proposal: Proposal
    change_set: ChangeSet
    validation: ValidationResult | None = None


@dataclass(frozen=True, slots=True)
class ProposalPage:
    data: tuple[Proposal, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class ResolveResult:
    resolution: Resolution
    conflicts: tuple[Conflict, ...]
    change_set_id: UUID | None = None
    revision: int | None = None
