"""Pydantic request/response schemas (API contract, exported to OpenAPI)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.terraform.domain.entities import TerraformPlan
from app.modules.terraform.domain.generation_spec import TerraformGenerationSpec
from app.modules.terraform.domain.value_objects import Coverage, UnmappedResource
from app.modules.terraform.ports.inbound import SpecIssue


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class CoverageOut(ApiModel):
    supported: int
    generic: int
    total: int


class UnmappedOut(ApiModel):
    address: str
    type: str
    file: str | None = None
    line: int | None = None
    reason: str | None = None


class ImportErrorOut(ApiModel):
    code: str
    message: str


class ImportJobOut(ApiModel):
    id: str
    architecture_id: str
    project_id: str
    status: str
    coverage: CoverageOut
    unmapped: list[UnmappedOut]
    redaction_count: int
    change_set_id: str | None = None
    proposal_id: str | None = None
    error: dict[str, Any] | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ImportJobPageOut(ApiModel):
    data: list[ImportJobOut]
    next_cursor: str | None = None


class ImportLogEntryOut(ApiModel):
    at: datetime
    type: str
    payload: dict[str, Any]


class ImportLogPageOut(ApiModel):
    data: list[ImportLogEntryOut]
    next_cursor: str | None = None


class StartImportForm(ApiModel):
    """Multipart form fields (the file arrives as ``UploadFile``)."""

    architecture: str = Field(min_length=1, max_length=64, description="Architecture public id (arc_…)")


__all__ = [
    "CoverageOut",
    "ImportJobOut",
    "ImportJobPageOut",
    "ImportLogEntryOut",
    "ImportLogPageOut",
    "UnmappedOut",
]


def coverage_out(coverage: Coverage) -> CoverageOut:
    return CoverageOut(supported=coverage.supported, generic=coverage.generic, total=coverage.total)


def unmapped_out(entries: list[UnmappedResource]) -> list[UnmappedOut]:
    return [
        UnmappedOut(
            address=entry.address,
            type=entry.type,
            file=entry.file,
            line=entry.line,
            reason=entry.reason,
        )
        for entry in entries
    ]


class StartExportIn(ApiModel):
    target: Literal["terraform", "opentofu"] = "terraform"


class ExportJobOut(ApiModel):
    id: str
    architecture_id: str
    version_id: str
    target: str
    status: str
    bundle_hash: str | None = None
    diagnostics: list[dict[str, Any]]
    download_url: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class ExportJobPageOut(ApiModel):
    data: list[ExportJobOut]
    next_cursor: str | None = None


class HclFileOut(ApiModel):
    """One rendered module file. Paths may contain folders (`modules/network/main.tf`)."""

    path: str
    content: str
    language: str = "hcl"


class HclDiagnosticOut(ApiModel):
    level: str
    code: str
    message: str
    address: str | None = None
    file: str | None = None
    line: int | None = None


class HclModuleOut(ApiModel):
    """The deterministic module for one version, rendered live for the editor preview (no job)."""

    version_id: str
    seq: int
    target: str
    files: list[HclFileOut]
    diagnostics: list[HclDiagnosticOut]
    bundle_hash: str
    components: int
    #: Graph revision rendered (the live view follows the head; 0 for a frozen version's preview).
    revision: int = 0
    #: `modules` (root + one module per domain) or `flat` (one file per resource type).
    layout: str = "modules"
    #: True when an approved generation plan shaped this render; otherwise an unreviewed preview.
    reviewed: bool = False
    #: The approved plan (`tfp_…`) applied, if any.
    plan_id: str | None = None
    #: The head moved past the revision the plan was approved against (re-plan suggested).
    plan_stale: bool = False


# --- generation plans ------------------------------------------------------------------------------


class SpecIssueOut(ApiModel):
    severity: Literal["error", "warning"]
    code: str
    #: Where in the spec (`variables[2].binds[0]`, `outputs[1]`, `environments[0].tfvars.x`).
    path: str
    message: str

    @classmethod
    def of(cls, issue: SpecIssue) -> "SpecIssueOut":
        return cls(severity=issue.severity, code=issue.code, path=issue.path, message=issue.message)


class PlanCheckStepOut(ApiModel):
    name: str
    ok: bool
    skipped: bool = False
    summary: str | None = None
    diagnostics: list[dict[str, Any]] = []


class PlanValidationOut(ApiModel):
    passed: bool
    bundle_hash: str | None = None
    steps: list[PlanCheckStepOut] = []
    repairs: int = 0


class TerraformPlanOut(ApiModel):
    """A generation plan. ``spec`` keeps Terraform's snake_case keys (it names Terraform things)."""

    id: str
    architecture_id: str
    status: Literal["draft", "approved", "superseded"]
    base_revision: int
    #: The live head's revision now; ``stale`` when it is past ``base_revision``.
    head_revision: int | None = None
    stale: bool = False
    spec: TerraformGenerationSpec
    summary: str | None = None
    validation: PlanValidationOut | None = None
    #: Problems of ``spec`` against the current head (errors block approval).
    issues: list[SpecIssueOut] = []
    run_id: str | None = None
    created_by: dict[str, Any]
    approved_by: dict[str, Any] | None = None
    approved_at: datetime | None = None
    created_at: datetime

    @classmethod
    def of(
        cls, plan: TerraformPlan, *, head_revision: int | None = None, issues: list[SpecIssue] | None = None
    ) -> "TerraformPlanOut":
        return cls(
            id=encode(IdPrefix.TERRAFORM_PLAN, plan.id),
            architecture_id=encode(IdPrefix.ARCHITECTURE, plan.architecture_id),
            status=plan.status.value,
            base_revision=plan.base_revision,
            head_revision=head_revision,
            stale=head_revision is not None and head_revision > plan.base_revision,
            spec=plan.spec,
            summary=plan.summary,
            validation=(
                PlanValidationOut.model_validate(plan.validation.model_dump()) if plan.validation else None
            ),
            issues=[SpecIssueOut.of(issue) for issue in issues or []],
            run_id=encode(IdPrefix.AGENT_RUN, plan.run_id) if plan.run_id else None,
            created_by=plan.created_by.model_dump(mode="json", by_alias=True, exclude_none=True),
            approved_by=(
                plan.approved_by.model_dump(mode="json", by_alias=True, exclude_none=True)
                if plan.approved_by
                else None
            ),
            approved_at=plan.approved_at,
            created_at=plan.created_at,
        )


class TerraformPlansOut(ApiModel):
    """The plan under review (newest draft, else the approved one), the one in force, the history."""

    latest: TerraformPlanOut | None = None
    approved: TerraformPlanOut | None = None
    history: list[TerraformPlanOut] = []


class SpecIn(ApiModel):
    spec: TerraformGenerationSpec


class SpecCheckOut(ApiModel):
    head_revision: int
    issues: list[SpecIssueOut]
