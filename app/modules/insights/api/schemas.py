"""Insights API schemas (camelCase at the edge, public ids only)."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.insights.application.dto import (
    ArchitectureSummary,
    Breakdown,
    CostHistory,
    CostSummary,
    ExpiringWaiver,
    Overview,
    SecuritySummary,
)
from app.modules.insights.domain.value_objects import CostStatus
from app.modules.insights.ports.outbound import ActivityEntry, RuleEntry, VersionEntry
from app.shared.vocabulary import ActorRef


def _run(run_id: UUID | None) -> str | None:
    return encode(IdPrefix.RUN, run_id) if run_id else None


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class ActorOut(ApiModel):
    type: str
    id: str
    name: str | None = None
    client: str | None = None

    @classmethod
    def of(cls, actor: ActorRef) -> ActorOut:
        return cls(type=actor.type.value, id=actor.id, name=actor.name, client=actor.client)


class SeverityCountsOut(ApiModel):
    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    info: int = 0
    total: int = 0


class LatestVersionOut(ApiModel):
    id: str
    seq: int
    label: str
    message: str
    created_at: datetime
    created_by: ActorOut

    @classmethod
    def of(cls, version: VersionEntry) -> LatestVersionOut:
        return cls(
            id=encode(IdPrefix.VERSION, version.id),
            seq=version.seq,
            label=version.label,
            message=version.message,
            created_at=version.created_at,
            created_by=ActorOut.of(version.created_by),
        )


class ArchitectureSummaryOut(ApiModel):
    id: str
    name: str
    project_id: str
    project_name: str
    provider: str
    region: str
    environment: str
    created_at: datetime
    latest_version: LatestVersionOut | None
    monthly_cents: int | None = Field(
        description="Newest saved estimate; null when costStatus is not 'priced'"
    )
    currency: str
    price_date: date | None
    cost_status: CostStatus
    findings: SeverityCountsOut
    waived_findings: int
    last_scan_at: datetime | None
    last_run_status: str | None
    scanning_run_id: str | None = None
    open_proposals: int
    sync_status: str | None

    @classmethod
    def of(cls, summary: ArchitectureSummary) -> ArchitectureSummaryOut:
        arc = summary.architecture
        return cls(
            id=encode(IdPrefix.ARCHITECTURE, arc.id),
            name=arc.name,
            project_id=encode(IdPrefix.PROJECT, arc.project_id),
            project_name=arc.project_name,
            provider=arc.provider,
            region=arc.region,
            environment=arc.environment,
            created_at=arc.created_at,
            latest_version=LatestVersionOut.of(summary.latest_version) if summary.latest_version else None,
            monthly_cents=summary.monthly_cents,
            currency=summary.currency,
            price_date=summary.price_date,
            cost_status=summary.cost_status,
            findings=SeverityCountsOut(**summary.findings),
            waived_findings=summary.waived,
            last_scan_at=summary.last_scan_at,
            last_run_status=summary.last_run_status,
            scanning_run_id=_run(summary.scanning_run_id),
            open_proposals=summary.open_proposals,
            sync_status=summary.sync_status,
        )


class ArchitectureListOut(ApiModel):
    data: list[ArchitectureSummaryOut]


class ArchitectureRefOut(ApiModel):
    id: str
    name: str
    project_id: str
    project_name: str
    environment: str
    region: str


def _ref(summary: ArchitectureSummary) -> ArchitectureRefOut:
    arc = summary.architecture
    return ArchitectureRefOut(
        id=encode(IdPrefix.ARCHITECTURE, arc.id),
        name=arc.name,
        project_id=encode(IdPrefix.PROJECT, arc.project_id),
        project_name=arc.project_name,
        environment=arc.environment,
        region=arc.region,
    )


class CostRankOut(ApiModel):
    architecture: ArchitectureRefOut
    monthly_cents: int


class ActivityOut(ApiModel):
    id: str
    occurred_at: datetime
    action: str
    outcome: str | None
    actor: ActorOut
    subject_type: str
    subject_id: str
    project_id: str | None
    architecture_id: str | None

    @classmethod
    def of(cls, event: ActivityEntry) -> ActivityOut:
        return cls(
            id=encode(IdPrefix.AUDIT_EVENT, event.id),
            occurred_at=event.occurred_at,
            action=event.action,
            outcome=event.outcome,
            actor=ActorOut.of(event.actor),
            subject_type=event.subject_type,
            subject_id=event.subject_id,
            project_id=encode(IdPrefix.PROJECT, event.project_id) if event.project_id else None,
            architecture_id=(
                encode(IdPrefix.ARCHITECTURE, event.architecture_id) if event.architecture_id else None
            ),
        )


class OverviewCountsOut(ApiModel):
    projects: int
    architectures: int
    versions_last_7_days: int
    open_proposals: int
    priced_architectures: int


class OverviewOut(ApiModel):
    counts: OverviewCountsOut
    total_monthly_cents: int
    currency: str
    findings: SeverityCountsOut
    sync_by_status: dict[str, int] = Field(description="Projects per Sync Health status")
    top_cost: list[CostRankOut]
    activity_visible: bool = Field(description="False for callers below admin: recentActivity is empty")
    recent_activity: list[ActivityOut]

    @classmethod
    def of(cls, view: Overview) -> OverviewOut:
        return cls(
            counts=OverviewCountsOut(
                projects=view.projects,
                architectures=view.architectures,
                versions_last_7_days=view.versions_last_7_days,
                open_proposals=view.open_proposals,
                priced_architectures=view.priced_architectures,
            ),
            total_monthly_cents=view.total_monthly_cents,
            currency=view.currency,
            findings=SeverityCountsOut(**view.findings),
            sync_by_status=view.sync_by_status,
            top_cost=[
                CostRankOut(architecture=_ref(summary), monthly_cents=summary.monthly_cents or 0)
                for summary in view.top_cost
            ],
            activity_visible=view.activity_visible,
            recent_activity=[ActivityOut.of(event) for event in view.recent_activity],
        )


class BreakdownOut(ApiModel):
    key: str
    label: str
    monthly_cents: int
    architectures: int

    @classmethod
    def of(cls, item: Breakdown, *, prefix: IdPrefix | None = None) -> BreakdownOut:
        key = encode(prefix, UUID(item.key)) if prefix else item.key
        return cls(
            key=key, label=item.label, monthly_cents=item.monthly_cents, architectures=item.architectures
        )


class ArchitectureCostOut(ApiModel):
    architecture: ArchitectureRefOut
    monthly_cents: int
    price_date: date | None
    by_category: dict[str, int]


class UnpricedOut(ApiModel):
    architecture: ArchitectureRefOut
    cost_status: CostStatus


class CostSummaryOut(ApiModel):
    total_monthly_cents: int
    currency: str
    by_environment: list[BreakdownOut]
    by_region: list[BreakdownOut]
    by_project: list[BreakdownOut] = Field(description="key is the project id (prj_…)")
    by_category: list[BreakdownOut]
    by_architecture: list[ArchitectureCostOut]
    unpriced_architectures: list[UnpricedOut]

    @classmethod
    def of(cls, view: CostSummary) -> CostSummaryOut:
        return cls(
            total_monthly_cents=view.total_monthly_cents,
            currency=view.currency,
            by_environment=[BreakdownOut.of(item) for item in view.by_environment],
            by_region=[BreakdownOut.of(item) for item in view.by_region],
            by_project=[BreakdownOut.of(item, prefix=IdPrefix.PROJECT) for item in view.by_project],
            by_category=[BreakdownOut.of(item) for item in view.by_category],
            by_architecture=[
                ArchitectureCostOut(
                    architecture=_ref(summary),
                    monthly_cents=summary.monthly_cents or 0,
                    price_date=summary.price_date,
                    by_category=summary.by_category,
                )
                for summary in view.by_architecture
            ],
            unpriced_architectures=[
                UnpricedOut(architecture=_ref(summary), cost_status=summary.cost_status)
                for summary in view.unpriced
            ],
        )


class ArchitectureFindingsOut(ApiModel):
    architecture: ArchitectureRefOut
    findings: SeverityCountsOut
    waived: int
    last_scan_at: datetime | None
    last_run_status: str | None
    scanning_run_id: str | None = None
    scanned_version_id: str | None


class RuleCountOut(ApiModel):
    rule_id: str
    tool: str
    severity: str
    title: str
    count: int
    architectures: int

    @classmethod
    def of(cls, rule: RuleEntry) -> RuleCountOut:
        return cls(
            rule_id=rule.rule_id,
            tool=rule.tool,
            severity=rule.severity,
            title=rule.title,
            count=rule.count,
            architectures=rule.architectures,
        )


class ExpiringWaiverOut(ApiModel):
    architecture_id: str
    architecture_name: str
    finding_id: str | None
    rule_id: str | None
    title: str | None
    severity: str | None
    reason: str
    expires_at: datetime

    @classmethod
    def of(cls, waiver: ExpiringWaiver) -> ExpiringWaiverOut:
        return cls(
            architecture_id=encode(IdPrefix.ARCHITECTURE, waiver.architecture.id),
            architecture_name=waiver.architecture.name,
            finding_id=encode(IdPrefix.FINDING, waiver.finding_id) if waiver.finding_id else None,
            rule_id=waiver.rule_id,
            title=waiver.title,
            severity=waiver.severity,
            reason=waiver.reason,
            expires_at=waiver.expires_at,
        )


class SecuritySummaryOut(ApiModel):
    findings: SeverityCountsOut
    waived: int
    scanned_architectures: int
    unscanned_architectures: int
    by_architecture: list[ArchitectureFindingsOut] = Field(description="Most critical first")
    top_rules: list[RuleCountOut]
    expiring_waivers: list[ExpiringWaiverOut] = Field(description="Active waivers expiring within 14 days")

    @classmethod
    def of(cls, view: SecuritySummary) -> SecuritySummaryOut:
        return cls(
            findings=SeverityCountsOut(**view.findings),
            waived=view.waived,
            scanned_architectures=view.scanned_architectures,
            unscanned_architectures=view.unscanned_architectures,
            by_architecture=[
                ArchitectureFindingsOut(
                    architecture=_ref(summary),
                    findings=SeverityCountsOut(**summary.findings),
                    waived=summary.waived,
                    last_scan_at=summary.last_scan_at,
                    last_run_status=summary.last_run_status,
                    scanning_run_id=_run(summary.scanning_run_id),
                    scanned_version_id=(
                        encode(IdPrefix.VERSION, summary.scanned_version_id)
                        if summary.scanned_version_id
                        else None
                    ),
                )
                for summary in view.by_architecture
            ],
            top_rules=[RuleCountOut.of(rule) for rule in view.top_rules],
            expiring_waivers=[ExpiringWaiverOut.of(waiver) for waiver in view.expiring_waivers],
        )


class CostPointOut(ApiModel):
    version_id: str
    seq: int
    label: str
    created_at: datetime
    total_cents: int | None = Field(description="Newest saved estimate of that version; null if never priced")


class CostHistoryOut(ApiModel):
    currency: str
    data: list[CostPointOut] = Field(description="Oldest first (ascending seq)")

    @classmethod
    def of(cls, view: CostHistory) -> CostHistoryOut:
        return cls(
            currency=view.currency,
            data=[
                CostPointOut(
                    version_id=encode(IdPrefix.VERSION, point.version.id),
                    seq=point.version.seq,
                    label=point.version.label,
                    created_at=point.version.created_at,
                    total_cents=point.total_cents,
                )
                for point in view.points
            ],
        )
