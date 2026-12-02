"""Public contract of this module: the render facade + DTOs other modules may import.

``evidence`` calls :meth:`TerraformPort.render` to get HCL bytes for a scan; it never touches the
terraform tables or the job runner.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from app.shared.vocabulary import ActorRef


@dataclass(frozen=True, slots=True)
class HclDiagnosticDTO:
    level: str  # 'warning' | 'error'
    code: str
    message: str
    address: str | None = None
    file: str | None = None
    line: int | None = None


@dataclass(frozen=True, slots=True)
class HclModuleDTO:
    version_id: UUID
    seq: int
    files: dict[str, str]
    bundle_hash: str
    components: int
    diagnostics: list[HclDiagnosticDTO] = field(default_factory=list)
    #: Rendered Terraform address (``aws_s3_bucket.invoices``) → component id. Scanner findings
    #: are pinned to components through this map; generic/unrendered kinds are absent.
    addresses: dict[str, UUID] = field(default_factory=dict)


class TerraformPort(Protocol):
    """Render a version to deterministic HCL (no job, no artifact, no HTTP)."""

    async def render(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        target: str = "terraform",
    ) -> HclModuleDTO | None: ...


class DraftRenderPort(Protocol):
    """Render a graph that is not a version (agents verify drafts before a person accepts).

    ``proposal_id`` renders the graph the proposal would produce; ``None`` renders the live head.
    The DTO's ``version_id`` is the proposal (or architecture) id and ``seq`` is 0."""

    async def render_draft(
        self, org_id: UUID, architecture_id: UUID, proposal_id: UUID | None = None
    ) -> HclModuleDTO | None: ...


@dataclass(frozen=True, slots=True)
class PlanImportRequest:
    """A ``plan.json`` produced by CI or a repository sync, imported as a proposal."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    requested_by: ActorRef
    document: dict[str, Any]
    idempotency_key: str
    commit_sha: str | None = None
    branch: str | None = None
    root_path: str | None = None


@dataclass(frozen=True, slots=True)
class PlanImportResult:
    import_id: UUID
    status: str  # succeeded | failed | quarantined
    coverage: dict[str, int]
    unmapped: tuple[str, ...]
    change_set_id: UUID | None
    proposal_id: UUID | None
    error: dict[str, Any] | None = None


class PlanImportPort(Protocol):
    """Run the importer synchronously (sanitize → map → propose); never applies."""

    async def import_plan(self, request: PlanImportRequest) -> PlanImportResult: ...
