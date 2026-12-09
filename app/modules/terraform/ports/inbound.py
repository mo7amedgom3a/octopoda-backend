"""Public contract of this module: the render facade + DTOs other modules may import.

``evidence`` calls :meth:`TerraformPort.render` to get HCL bytes for a scan; it never touches the
terraform tables or the job runner.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID

from app.modules.terraform.domain.entities import TerraformPlan
from app.modules.terraform.domain.generation_spec import TerraformGenerationSpec
from app.modules.terraform.domain.value_objects import CheckStep, ValidationReport
from app.shared.authz import ActorContext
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
    #: The graph revision the module was rendered from (the live head's revision for a draft).
    graph_revision: int = 0


class TerraformPort(Protocol):
    """Render a version to deterministic HCL (no job, no artifact, no HTTP)."""

    async def render(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        target: str = "terraform",
        layout: str | None = None,
        spec: TerraformGenerationSpec | None = None,
    ) -> HclModuleDTO | None: ...


class DraftRenderPort(Protocol):
    """Render a graph that is not a version (agents verify drafts before a person accepts).

    ``proposal_id`` renders the graph the proposal would produce; ``None`` renders the live head.
    The DTO's ``version_id`` is the proposal (or architecture) id and ``seq`` is 0."""

    async def render_draft(
        self,
        org_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID | None = None,
        *,
        layout: str | None = None,
        ops: Sequence[dict[str, Any]] | None = None,
        spec: TerraformGenerationSpec | None = None,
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
    #: Reconcile against the head (add/update/remove) instead of adding everything; an empty
    #: result is "in sync" — no proposal, not a failure. Two-way git sync sets this.
    reconcile: bool = False
    #: ``ExportBaseline.to_dict()`` of what the platform last pushed to this root (the merge base:
    #: rendered addresses → components, glue addresses, pushed values). ``None`` for hand-written.
    baseline: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class PlanImportResult:
    import_id: UUID
    status: str  # succeeded | failed | quarantined
    coverage: dict[str, int]
    unmapped: tuple[str, ...]
    change_set_id: UUID | None
    proposal_id: UUID | None
    error: dict[str, Any] | None = None
    #: ``True`` when a reconcile found nothing to change (no proposal was created).
    in_sync: bool = False
    #: ``ReconcilePlan.summary()`` when ``reconcile`` was requested (matched/added/updated/removed).
    reconcile: dict[str, Any] | None = None


class GitExportPort(Protocol):
    """Render a version for a repository's managed folder, and the merge base of the next sync."""

    async def render_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, managed_root: str
    ) -> HclModuleDTO | None: ...

    async def baseline(
        self,
        plan_document: Mapping[str, Any] | None,
        addresses: Mapping[str, UUID],
        files: Mapping[str, str],
    ) -> dict[str, Any]:
        """``ExportBaseline.to_dict()``; without a plan only addresses/glue are known."""
        ...


class PlanImportPort(Protocol):
    """Run the importer synchronously (sanitize → map → propose); never applies."""

    async def import_plan(self, request: PlanImportRequest) -> PlanImportResult: ...


# --- generation plans (the IaC agent plans, a person approves) -------------------------------------


@dataclass(frozen=True, slots=True)
class SpecIssue:
    severity: Literal["error", "warning"]
    code: str
    #: Where in the spec: ``variables[2].binds[0]``, ``outputs[1]``, ``environments[0].tfvars.x``.
    path: str
    message: str


@dataclass(frozen=True, slots=True)
class ComponentFacts:
    """One component as the planner sees it: literal values it may bind, what is already wired."""

    handle: str
    kind: str
    literals: dict[str, Any]
    wired: tuple[str, ...]
    redacted: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlanContext:
    head_revision: int
    components: tuple[ComponentFacts, ...]
    approved: TerraformPlan | None = None


class TerraformPlanPort(Protocol):
    """What the IaC agent needs to write a generation plan; approval stays with people (the API)."""

    async def context(self, org_id: UUID, architecture_id: UUID) -> PlanContext: ...

    async def check(
        self, org_id: UUID, architecture_id: UUID, spec: TerraformGenerationSpec
    ) -> tuple[int, list[SpecIssue]]:
        """(head revision, issues) of ``spec`` against the live head."""
        ...

    async def preview(
        self, org_id: UUID, architecture_id: UUID, spec: TerraformGenerationSpec | None
    ) -> HclModuleDTO: ...

    async def save_draft(
        self,
        actor: ActorContext,
        architecture_id: UUID,
        spec: TerraformGenerationSpec,
        *,
        base_revision: int,
        summary: str | None = None,
        validation: ValidationReport | None = None,
        run_id: UUID | None = None,
    ) -> TerraformPlan: ...


__all__ = [
    "CheckStep",
    "ComponentFacts",
    "DraftRenderPort",
    "HclDiagnosticDTO",
    "HclModuleDTO",
    "PlanContext",
    "PlanImportPort",
    "PlanImportRequest",
    "PlanImportResult",
    "SpecIssue",
    "TerraformGenerationSpec",
    "TerraformPlan",
    "TerraformPlanPort",
    "TerraformPort",
    "ValidationReport",
]
