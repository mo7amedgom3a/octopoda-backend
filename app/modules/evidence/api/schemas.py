"""Pydantic request/response schemas for evidence (camelCase at the edge)."""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.evidence.application.dto import EstimateView, FindingPage, RunView
from app.modules.evidence.application.quick_checks import QuickCheckReport
from app.modules.evidence.domain.entities import (
    CostEstimate,
    CostLine,
    Finding,
    FindingWaiver,
    RunStep,
    ScanPolicy,
)
from app.modules.evidence.ports.inbound import FindingDTO, FindingsDeltaDTO, VersionScanDTO
from app.modules.evidence.ports.outbound import VersionRef


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class RunStepOut(ApiModel):
    name: str
    status: str
    attempt: int
    duration_ms: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    message: str | None = None


class ArtifactOut(ApiModel):
    name: str
    sha256: str | None = None
    size_bytes: int | None = None


class RunSummaryOut(ApiModel):
    total: int = 0
    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    info: int = 0
    unmapped: int = 0
    orphaned: int = 0


class RunOut(ApiModel):
    id: str
    architecture_id: str
    version_id: str | None
    kind: str
    trigger: str
    status: str
    steps: list[RunStepOut]
    tool_versions: dict[str, Any]
    error: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    summary: RunSummaryOut
    estimate_total_cents: int | None = None
    artifacts: list[ArtifactOut] = []

    @classmethod
    def of(cls, view: RunView) -> "RunOut":
        run = view.run
        return cls(
            id=encode(IdPrefix.RUN, run.id),
            architecture_id=encode(IdPrefix.ARCHITECTURE, run.architecture_id),
            version_id=encode(IdPrefix.VERSION, run.version_id) if run.version_id else None,
            kind=run.kind.value,
            trigger=run.trigger,
            status=run.status.value,
            steps=[_step_out(step) for step in view.steps],
            tool_versions=dict(run.tool_versions),
            error=run.error,
            created_at=run.created_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            summary=_summary_out(view.findings),
            estimate_total_cents=view.estimate_total_cents,
            artifacts=[
                ArtifactOut(name=item.name, sha256=item.sha256, size_bytes=item.size_bytes)
                for item in run.artifacts
            ],
        )


class WaiverOut(ApiModel):
    id: str
    reason: str
    waived_by: str
    expires_at: datetime | None = None
    created_at: datetime

    @classmethod
    def of(cls, waiver: FindingWaiver) -> "WaiverOut":
        return cls(
            id=encode(IdPrefix.EVIDENCE, waiver.id),
            reason=waiver.reason,
            waived_by=str(waiver.waived_by),
            expires_at=waiver.expires_at,
            created_at=waiver.created_at,
        )


class ScanTerminalTicketOut(ApiModel):
    ticket: str
    workspace_id: str
    path: str
    url: str | None
    protocol: str
    expires_at: datetime
    ttl_seconds: int

    @classmethod
    def of(cls, view: Any) -> "ScanTerminalTicketOut":
        return cls(
            ticket=view.ticket,
            workspace_id=view.workspace_id,
            path=view.path,
            url=view.url,
            protocol=view.protocol,
            expires_at=view.expires_at,
            ttl_seconds=view.ttl_seconds,
        )


class FindingOut(ApiModel):
    id: str
    rule_id: str
    tool: str
    severity: str
    title: str
    message: str
    component_id: str | None
    connection_id: str | None
    file: str | None
    line: int | None
    frameworks: list[str]
    status: str
    first_seen_at: datetime
    last_seen_at: datetime
    version_id: str | None
    run_id: str | None
    orphaned_at: datetime | None = None
    waiver: WaiverOut | None = None

    @classmethod
    def of(cls, finding: Finding, waiver: FindingWaiver | None = None) -> "FindingOut":
        return cls(
            id=encode(IdPrefix.FINDING, finding.id),
            rule_id=finding.rule_id,
            tool=finding.tool.value,
            severity=finding.severity.value,
            title=finding.title,
            message=finding.message,
            component_id=(encode(IdPrefix.COMPONENT, finding.component_id) if finding.component_id else None),
            connection_id=(encode(IdPrefix.EDGE, finding.connection_id) if finding.connection_id else None),
            file=finding.file,
            line=finding.line,
            frameworks=list(finding.frameworks),
            status=finding.status.value,
            first_seen_at=finding.first_seen_at,
            last_seen_at=finding.last_seen_at,
            version_id=encode(IdPrefix.VERSION, finding.version_id) if finding.version_id else None,
            run_id=encode(IdPrefix.RUN, finding.run_id) if finding.run_id else None,
            orphaned_at=finding.orphaned_at,
            waiver=WaiverOut.of(waiver) if waiver is not None else None,
        )


def finding_dto_out(finding: FindingDTO) -> FindingOut:
    return FindingOut(
        id=encode(IdPrefix.FINDING, finding.id),
        rule_id=finding.rule_id,
        tool=finding.tool,
        severity=finding.severity.value,
        title=finding.title,
        message=finding.message,
        component_id=encode(IdPrefix.COMPONENT, finding.component_id) if finding.component_id else None,
        connection_id=encode(IdPrefix.EDGE, finding.connection_id) if finding.connection_id else None,
        file=finding.file,
        line=finding.line,
        frameworks=list(finding.frameworks),
        status=finding.status,
        first_seen_at=finding.first_seen_at,
        last_seen_at=finding.last_seen_at,
        version_id=encode(IdPrefix.VERSION, finding.version_id) if finding.version_id else None,
        run_id=encode(IdPrefix.RUN, finding.run_id) if finding.run_id else None,
        orphaned_at=finding.orphaned_at,
    )


class VersionScanOut(ApiModel):
    version_id: str
    seq: int
    label: str
    scanned: bool
    run_id: str | None = None
    run_status: str | None = None

    @classmethod
    def of(cls, version: VersionRef, scan: VersionScanDTO) -> "VersionScanOut":
        return cls(
            version_id=encode(IdPrefix.VERSION, version.id),
            seq=version.seq,
            label=version.label,
            scanned=scan.scanned,
            run_id=encode(IdPrefix.RUN, scan.run_id) if scan.run_id else None,
            run_status=scan.run_status,
        )


class FindingsDeltaOut(ApiModel):
    """New / fixed findings from ``fromVersion`` to ``toVersion`` (by stable fingerprint)."""

    architecture_id: str
    from_version: VersionScanOut
    to_version: VersionScanOut
    complete: bool
    truncated: bool
    new: list[FindingOut]
    fixed: list[FindingOut]
    new_by_severity: dict[str, int]
    fixed_by_severity: dict[str, int]
    unchanged: int
    waived: int

    @classmethod
    def of(cls, base: VersionRef, head: VersionRef, delta: FindingsDeltaDTO) -> "FindingsDeltaOut":
        return cls(
            architecture_id=encode(IdPrefix.ARCHITECTURE, delta.architecture_id),
            from_version=VersionScanOut.of(base, delta.base),
            to_version=VersionScanOut.of(head, delta.head),
            complete=delta.complete,
            truncated=delta.truncated,
            new=[finding_dto_out(item) for item in delta.new],
            fixed=[finding_dto_out(item) for item in delta.fixed],
            new_by_severity=dict(delta.new_by_severity),
            fixed_by_severity=dict(delta.fixed_by_severity),
            unchanged=delta.unchanged,
            waived=delta.waived,
        )


class FindingPageOut(ApiModel):
    data: list[FindingOut]
    summary: RunSummaryOut
    next_cursor: str | None = None

    @classmethod
    def of(cls, page: FindingPage) -> "FindingPageOut":
        return cls(
            data=[FindingOut.of(finding, page.waivers.get(finding.fingerprint)) for finding in page.data],
            summary=_summary_out(page.summary),
            next_cursor=page.next_cursor,
        )


class UnpricedOut(ApiModel):
    component_id: str | None = None
    type_key: str
    reason: str


class AssumptionsOut(ApiModel):
    region: str
    profile: str | None = None
    price_book_version: str | None = None
    requests_per_month: int | None = None
    rps: float | None = None
    notes: list[str] = []
    unpriced: list[UnpricedOut] = []
    hints: list[str] = []


class WaiveFindingIn(ApiModel):
    reason: str
    expires_at: datetime | None = None


class FixFindingIn(ApiModel):
    title: str | None = None
    ops: list[dict[str, Any]]


class ProposalRefOut(ApiModel):
    proposal_id: str
    change_set_id: str


class EstimateLineOut(ApiModel):
    component_id: str | None
    label: str
    monthly_cents: int
    category: str
    is_hidden: bool
    formula: str | None = None
    hint: str | None = None

    @classmethod
    def of(cls, line: CostLine) -> "EstimateLineOut":
        usage = line.usage or {}
        return cls(
            component_id=encode(IdPrefix.COMPONENT, line.component_id) if line.component_id else None,
            label=line.label,
            monthly_cents=line.monthly_cents,
            category=str(usage.get("category") or ""),
            is_hidden=bool(usage.get("hidden")),
            formula=str(usage["formula"]) if usage.get("formula") else None,
            hint=str(usage["hint"]) if usage.get("hint") else None,
        )


class ProposalImpactOut(ApiModel):
    proposal_id: str
    architecture_id: str
    base_revision: int
    current_total_cents: int
    proposed_total_cents: int
    cost_delta_cents: int
    findings_delta: int | None = None
    findings_delta_status: str
    notes: list[str] = []


class QuickCheckOut(ApiModel):
    rule_id: str
    severity: str
    title: str
    component_id: str
    handle: str
    kind: str
    remediation: str
    source: str = "quick"


class QuickChecksOut(ApiModel):
    """Instant rules over the live graph (or a proposal's graph); a full scan follows separately."""

    architecture_id: str
    revision: int
    checks: list[QuickCheckOut]
    counts: dict[str, int]

    @classmethod
    def of(cls, report: "QuickCheckReport") -> "QuickChecksOut":
        counts: dict[str, int] = {}
        for item in report.checks:
            counts[item.severity.value] = counts.get(item.severity.value, 0) + 1
        return cls(
            architecture_id=encode(IdPrefix.ARCHITECTURE, report.architecture_id),
            revision=report.revision,
            checks=[
                QuickCheckOut(
                    rule_id=item.rule_id,
                    severity=item.severity.value,
                    title=item.title,
                    component_id=encode(IdPrefix.COMPONENT, item.component_id),
                    handle=item.handle,
                    kind=item.kind,
                    remediation=item.remediation,
                )
                for item in report.checks
            ],
            counts=counts,
        )


class EstimateOut(ApiModel):
    evidence_id: str | None
    version_id: str | None
    total_cents: int
    currency: str
    basis: str
    price_date: date
    unallocated_cents: int
    hidden_cents: int
    assumptions: AssumptionsOut
    lines: list[EstimateLineOut]

    @classmethod
    def of(cls, view: EstimateView) -> "EstimateOut":
        estimate = view.estimate
        return cls(
            evidence_id=(encode(IdPrefix.EVIDENCE, estimate.evidence_id) if estimate.evidence_id else None),
            version_id=encode(IdPrefix.VERSION, estimate.version_id) if estimate.version_id else None,
            total_cents=estimate.total_cents,
            currency=estimate.currency,
            basis=estimate.basis.value,
            price_date=estimate.price_date,
            unallocated_cents=estimate.unallocated_cents,
            hidden_cents=estimate.assumptions.hidden_cents,
            assumptions=_assumptions_out(estimate),
            lines=[EstimateLineOut.of(line) for line in view.lines],
        )


def _step_out(step: RunStep) -> RunStepOut:
    message: str | None = None
    output = step.output or {}
    if isinstance(output.get("error"), dict):
        message = str(output["error"].get("message") or output["error"].get("code") or "")
    elif output.get("message"):
        message = str(output["message"])
    elif output.get("warnings"):
        warnings = output["warnings"]
        if isinstance(warnings, list) and warnings:
            message = "; ".join(str(item) for item in warnings[:3])
    return RunStepOut(
        name=step.name,
        status=step.status.value,
        attempt=step.attempt,
        duration_ms=step.duration_ms,
        started_at=step.started_at,
        finished_at=step.finished_at,
        message=message or None,
    )


def _summary_out(summary: dict[str, int]) -> RunSummaryOut:
    return RunSummaryOut(
        total=summary.get("total", 0),
        critical=summary.get("critical", 0),
        high=summary.get("high", 0),
        medium=summary.get("medium", 0),
        low=summary.get("low", 0),
        info=summary.get("info", 0),
        unmapped=summary.get("unmapped", 0),
        orphaned=summary.get("orphaned", 0),
    )


def _assumptions_out(estimate: CostEstimate) -> AssumptionsOut:
    assumptions = estimate.assumptions
    return AssumptionsOut(
        region=assumptions.region,
        profile=assumptions.profile,
        price_book_version=assumptions.price_book_version,
        requests_per_month=assumptions.requests_per_month,
        rps=assumptions.rps,
        notes=list(assumptions.notes),
        unpriced=[
            UnpricedOut(
                component_id=str(item.get("componentId")) if item.get("componentId") else None,
                type_key=str(item.get("typeKey") or ""),
                reason=str(item.get("reason") or ""),
            )
            for item in assumptions.unpriced
            if isinstance(item, dict)
        ],
        hints=list(assumptions.hints),
    )


__all__ = [
    "ArtifactOut",
    "AssumptionsOut",
    "EstimateLineOut",
    "EstimateOut",
    "FindingOut",
    "FindingPageOut",
    "FixFindingIn",
    "ProposalImpactOut",
    "ProposalRefOut",
    "RunOut",
    "RunStepOut",
    "RunSummaryOut",
    "UnpricedOut",
    "WaiveFindingIn",
    "WaiverOut",
]


class ScanPolicyIn(ApiModel):
    auto_scan: bool


class ScanPolicyOut(ApiModel):
    """``autoScan``: scan each new version once edits have been quiet for ``quietSeconds``."""

    project_id: str
    auto_scan: bool
    quiet_seconds: int
    updated_at: datetime | None = None
    updated_by: str | None = None

    @classmethod
    def of(cls, policy: ScanPolicy, *, quiet_seconds: int, stored: bool) -> "ScanPolicyOut":
        return cls(
            project_id=encode(IdPrefix.PROJECT, policy.project_id),
            auto_scan=policy.auto_scan,
            quiet_seconds=quiet_seconds,
            updated_at=policy.updated_at if stored else None,
            updated_by=(policy.updated_by.name or policy.updated_by.id) if policy.updated_by else None,
        )
