"""Generation plans: draft a spec, check it, preview it, approve it.

The IaC agent (or a person) writes a ``TerraformGenerationSpec`` against the live head; it is
checked (``spec_check``), rendered and tested in the sandbox by the agent, then saved as a
``draft`` plan with its validation report. A person approves it (``approved``, the previous one
``superseded``) or edits it (a new draft). The approved spec then shapes every render of the
architecture's Terraform. A plan is *stale* while the head's graph revision is past the revision
it was checked against: it stays in force, and the UI offers to re-plan.
"""

from dataclasses import dataclass, field
from uuid import UUID

from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, encode
from app.modules.terraform.application.exporter import TerraformExporter, component_configs
from app.modules.terraform.application.policy import ERROR_NOT_FOUND, require_propose, require_read
from app.modules.terraform.application.spec_check import check_spec, errors, has_reference
from app.modules.terraform.domain.entities import TerraformPlan
from app.modules.terraform.domain.generation_spec import PlanStatus, TerraformGenerationSpec
from app.modules.terraform.domain.repositories import TerraformPlanRepository
from app.modules.terraform.domain.value_objects import ValidationReport
from app.modules.terraform.ports.inbound import ComponentFacts, HclModuleDTO, PlanContext, SpecIssue
from app.modules.terraform.ports.outbound import CatalogKinds, DraftGraphs, VersionSnapshot
from app.shared.audit import AuditAction, AuditEntry, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow

ERROR_SPEC = "OCTO_TF_422_SPEC"
ERROR_PLAN_STATE = "OCTO_TF_409_PLAN_STATE"
ERROR_NO_GRAPH = "OCTO_TF_404_GRAPH"
HISTORY_LIMIT = 20
#: Literal values shown to the planner per component (the rest is summarised as a count).
MAX_LITERALS = 40


class SpecRejectedError(OctopodaError):
    """The spec has errors against the current graph; ``details.issues`` lists them."""

    status_code = 422


@dataclass(frozen=True, slots=True)
class PlanView:
    plan: TerraformPlan
    head_revision: int
    issues: tuple[SpecIssue, ...] = field(default_factory=tuple)

    @property
    def stale(self) -> bool:
        return self.head_revision > self.plan.base_revision

    @property
    def public_id(self) -> str:
        return encode(IdPrefix.TERRAFORM_PLAN, self.plan.id)


class TerraformPlanService:
    def __init__(
        self,
        plans: TerraformPlanRepository,
        *,
        drafts: DraftGraphs,
        kinds: CatalogKinds,
        exporter: TerraformExporter,
        audit: AuditTrail | None = None,
    ) -> None:
        self._plans = plans
        self._drafts = drafts
        self._kinds = kinds
        self._exporter = exporter
        self._audit = audit or NullAuditTrail()

    # --- for the planner (an agent run, already authorised by the agents module) ---------------

    async def context(self, org_id: UUID, architecture_id: UUID) -> PlanContext:
        head = await self._head(org_id, architecture_id)
        rendered = await component_configs(head, self._kinds)
        facts = []
        for component in sorted(rendered.values(), key=lambda item: item.handle):
            literals = {
                key: value
                for key, value in component.config.items()
                if key not in {"tags", "depends_on"} and not has_reference(value)
            }
            facts.append(
                ComponentFacts(
                    handle=component.handle,
                    kind=component.kind,
                    literals=dict(list(sorted(literals.items()))[:MAX_LITERALS]),
                    wired=tuple(
                        sorted(key for key, value in component.config.items() if has_reference(value))
                    ),
                    redacted=component.redacted,
                )
            )
        approved = await self._plans.approved(org_id, architecture_id)
        return PlanContext(head_revision=head.graph_revision, components=tuple(facts), approved=approved)

    async def check(
        self, org_id: UUID, architecture_id: UUID, spec: TerraformGenerationSpec
    ) -> tuple[int, list[SpecIssue]]:
        head = await self._head(org_id, architecture_id)
        return head.graph_revision, check_spec(spec, await component_configs(head, self._kinds))

    async def preview(
        self, org_id: UUID, architecture_id: UUID, spec: TerraformGenerationSpec | None
    ) -> HclModuleDTO:
        module = await self._exporter.render_draft(org_id, architecture_id, spec=spec)
        if module is None:
            raise NotFoundError("Architecture graph not found", code=ERROR_NO_GRAPH)
        return module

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
    ) -> TerraformPlan:
        """A new draft replaces older drafts (never the approved plan, until it is approved)."""
        plan = TerraformPlan(
            org_id=actor.org_id,
            architecture_id=architecture_id,
            base_revision=base_revision,
            spec=spec,
            summary=(summary or "")[:4000] or None,
            validation=validation,
            run_id=run_id,
            created_by=actor.actor,
        )
        await self._plans.insert(plan)
        await self._plans.supersede_others(actor.org_id, architecture_id, plan.id, drafts_only=True)
        await self._record(actor, plan, AuditAction.TERRAFORM_PLAN_DRAFTED)
        return plan

    # --- for people (the API) ---------------------------------------------------------------------

    async def latest(self, actor: ActorContext, architecture_id: UUID) -> PlanView | None:
        require_read(actor)
        plan = await self._plans.latest(actor.org_id, architecture_id)
        if plan is None:
            return None
        return await self._view(actor.org_id, plan)

    async def approved(self, actor: ActorContext, architecture_id: UUID) -> PlanView | None:
        require_read(actor)
        plan = await self._plans.approved(actor.org_id, architecture_id)
        return await self._view(actor.org_id, plan) if plan is not None else None

    async def history(self, actor: ActorContext, architecture_id: UUID) -> list[TerraformPlan]:
        require_read(actor)
        return await self._plans.find(actor.org_id, architecture_id, limit=HISTORY_LIMIT)

    async def get(self, actor: ActorContext, architecture_id: UUID, plan_id: UUID) -> PlanView:
        require_read(actor)
        return await self._view(actor.org_id, await self._load(actor, architecture_id, plan_id))

    async def approve(self, actor: ActorContext, architecture_id: UUID, plan_id: UUID) -> PlanView:
        """Approve a draft that still checks clean against the current head (re-based onto it)."""
        require_propose(actor)
        plan = await self._load(actor, architecture_id, plan_id)
        if plan.status is not PlanStatus.DRAFT:
            raise ConflictError(
                f"Only a draft can be approved; this plan is {plan.status.value}", code=ERROR_PLAN_STATE
            )
        head_revision, issues = await self.check(actor.org_id, architecture_id, plan.spec)
        _reject(issues)
        plan.status = PlanStatus.APPROVED
        plan.base_revision = head_revision
        plan.approved_by = actor.actor
        plan.approved_at = utcnow()
        await self._plans.update(plan)
        await self._plans.supersede_others(actor.org_id, architecture_id, plan.id)
        await self._record(actor, plan, AuditAction.TERRAFORM_PLAN_APPROVED)
        return PlanView(plan=plan, head_revision=head_revision, issues=tuple(issues))

    async def edit(
        self, actor: ActorContext, architecture_id: UUID, plan_id: UUID, spec: TerraformGenerationSpec
    ) -> PlanView:
        """A person's edit of a plan: a new draft (not sandbox-tested) that must check clean."""
        require_propose(actor)
        source = await self._load(actor, architecture_id, plan_id)
        head_revision, issues = await self.check(actor.org_id, architecture_id, spec)
        _reject(issues)
        plan = await self.save_draft(
            actor,
            architecture_id,
            spec,
            base_revision=head_revision,
            summary=f"Edited from {encode(IdPrefix.TERRAFORM_PLAN, source.id)}",
        )
        return PlanView(plan=plan, head_revision=head_revision, issues=tuple(issues))

    async def in_force(self, actor: ActorContext, architecture_id: UUID) -> PlanView | None:
        """The approved plan that shapes renders, with staleness but without a spec check."""
        require_read(actor)
        plan = await self._plans.approved(actor.org_id, architecture_id)
        if plan is None:
            return None
        head = await self._drafts.head(actor.org_id, architecture_id)
        return PlanView(plan=plan, head_revision=head.graph_revision if head else plan.base_revision)

    async def approved_spec(self, org_id: UUID, architecture_id: UUID) -> TerraformGenerationSpec | None:
        """The spec in force for renders and exports (``None`` → the plain exporter output)."""
        plan = await self._plans.approved(org_id, architecture_id)
        return plan.spec if plan is not None else None

    # --- helpers ---------------------------------------------------------------------------------

    async def _head(self, org_id: UUID, architecture_id: UUID) -> VersionSnapshot:
        head = await self._drafts.head(org_id, architecture_id)
        if head is None:
            raise NotFoundError("Architecture graph not found", code=ERROR_NO_GRAPH)
        return head

    async def _view(self, org_id: UUID, plan: TerraformPlan) -> PlanView:
        head_revision, issues = await self.check(org_id, plan.architecture_id, plan.spec)
        return PlanView(plan=plan, head_revision=head_revision, issues=tuple(issues))

    async def _load(self, actor: ActorContext, architecture_id: UUID, plan_id: UUID) -> TerraformPlan:
        plan = await self._plans.get(actor.org_id, plan_id)
        if plan is None or plan.architecture_id != architecture_id:
            raise NotFoundError("Terraform plan not found", code=ERROR_NOT_FOUND)
        return plan

    async def _record(self, actor: ActorContext, plan: TerraformPlan, action: AuditAction) -> None:
        await self._audit.record(
            AuditEntry(
                org_id=actor.org_id,
                actor=actor.actor,
                action=action,
                subject_type="terraform_plan",
                subject_id=encode(IdPrefix.TERRAFORM_PLAN, plan.id),
                architecture_id=plan.architecture_id,
                detail={
                    "status": plan.status.value,
                    "baseRevision": plan.base_revision,
                    "variables": len(plan.spec.variables),
                },
            )
        )


def _reject(issues: list[SpecIssue]) -> None:
    blocking = errors(issues)
    if blocking:
        raise SpecRejectedError(
            f"The spec has {len(blocking)} error(s) against the current architecture",
            code=ERROR_SPEC,
            details={
                "issues": [
                    {
                        "severity": issue.severity,
                        "code": issue.code,
                        "path": issue.path,
                        "message": issue.message,
                    }
                    for issue in blocking
                ]
            },
        )


__all__ = [
    "ERROR_SPEC",
    "ComponentFacts",
    "PlanContext",
    "PlanView",
    "SpecRejectedError",
    "TerraformPlanService",
]
