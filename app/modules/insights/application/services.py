"""Insights use cases: org dashboards assembled from batched reads of other modules.

One summary pass (``_summaries``) answers every org page: a handful of grouped queries for the
whole org, never one request per architecture. Cost comes from *saved* estimates, so an
architecture in an unpriced region shows ``costStatus`` instead of failing the page.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from app.modules.insights.application.dto import (
    ArchitectureSummary,
    Breakdown,
    CostHistory,
    CostPoint,
    CostSummary,
    ExpiringWaiver,
    Overview,
    SecuritySummary,
)
from app.modules.insights.application.policy import can_read_activity, ensure_project_visible, require_read
from app.modules.insights.domain.value_objects import SEVERITIES, CostStatus
from app.modules.insights.ports.outbound import (
    ActivityReader,
    ArchitectureDirectory,
    ArchitectureEntry,
    EstimateEntry,
    EvidenceReader,
    PricingReader,
    ProposalReader,
    ScanEntry,
    SyncReader,
    VersionReader,
)
from app.shared.authz import ActorContext
from app.shared.clock import utcnow

CURRENCY = "USD"
TOP_COST = 5
TOP_RULES = 10
RECENT_ACTIVITY = 10
WAIVER_WINDOW = timedelta(days=14)
HISTORY_DEFAULT = 20
HISTORY_MAX = 100


@dataclass(frozen=True, slots=True)
class ArchitectureFilter:
    project_id: UUID | None = None
    environment: str | None = None
    region: str | None = None

    def matches(self, entry: ArchitectureEntry) -> bool:
        return (
            (self.project_id is None or entry.project_id == self.project_id)
            and (self.environment is None or entry.environment == self.environment)
            and (self.region is None or entry.region == self.region)
        )


class InsightsService:
    def __init__(
        self,
        *,
        directory: ArchitectureDirectory,
        versions: VersionReader,
        evidence: EvidenceReader,
        proposals: ProposalReader,
        sync: SyncReader,
        pricing: PricingReader,
        activity: ActivityReader,
    ) -> None:
        self._directory = directory
        self._versions = versions
        self._evidence = evidence
        self._proposals = proposals
        self._sync = sync
        self._pricing = pricing
        self._activity = activity

    # --- use cases -----------------------------------------------------------------------------

    async def architectures(
        self, actor: ActorContext, flt: ArchitectureFilter | None = None
    ) -> list[ArchitectureSummary]:
        require_read(actor)
        return await self._summaries(actor, flt or ArchitectureFilter())

    async def overview(self, actor: ActorContext) -> Overview:
        require_read(actor)
        summaries = await self._summaries(actor, ArchitectureFilter())
        ids = [summary.architecture.id for summary in summaries]
        projects = await self._directory.project_count(actor.org_id, project_ids=actor.project_ids)
        recent = await self._versions.count_since(actor.org_id, ids, utcnow() - timedelta(days=7))
        sync_by_project: dict[UUID, str] = {}
        for summary in summaries:
            if summary.sync_status is not None:
                sync_by_project[summary.architecture.project_id] = summary.sync_status
        sync_by_status: dict[str, int] = defaultdict(int)
        for status in sync_by_project.values():
            sync_by_status[status] += 1
        visible = can_read_activity(actor)
        activity = (
            await self._activity.recent(actor.org_id, limit=RECENT_ACTIVITY, project_ids=actor.project_ids)
            if visible
            else []
        )
        priced = [summary for summary in summaries if summary.monthly_cents is not None]
        return Overview(
            projects=projects,
            architectures=len(summaries),
            versions_last_7_days=recent,
            open_proposals=sum(summary.open_proposals for summary in summaries),
            total_monthly_cents=sum(summary.monthly_cents or 0 for summary in priced),
            currency=CURRENCY,
            priced_architectures=len(priced),
            findings=_sum_findings(summaries),
            sync_by_status=dict(sync_by_status),
            top_cost=tuple(sorted(priced, key=lambda s: -(s.monthly_cents or 0))[:TOP_COST]),
            activity_visible=visible,
            recent_activity=tuple(activity),
        )

    async def cost_summary(self, actor: ActorContext) -> CostSummary:
        require_read(actor)
        summaries = await self._summaries(actor, ArchitectureFilter())
        priced = [summary for summary in summaries if summary.monthly_cents is not None]
        categories: dict[str, int] = defaultdict(int)
        category_arcs: dict[str, int] = defaultdict(int)
        for summary in priced:
            for name, cents in summary.by_category.items():
                categories[name] += cents
                category_arcs[name] += 1
        return CostSummary(
            total_monthly_cents=sum(summary.monthly_cents or 0 for summary in priced),
            currency=CURRENCY,
            by_environment=_breakdown(
                priced, lambda s: (s.architecture.environment, s.architecture.environment)
            ),
            by_region=_breakdown(priced, lambda s: (s.architecture.region, s.architecture.region)),
            by_project=_breakdown(
                priced, lambda s: (str(s.architecture.project_id), s.architecture.project_name)
            ),
            by_category=tuple(
                Breakdown(key=name, label=name, monthly_cents=cents, architectures=category_arcs[name])
                for name, cents in sorted(categories.items(), key=lambda item: (-item[1], item[0]))
            ),
            by_architecture=tuple(
                sorted(priced, key=lambda s: (-(s.monthly_cents or 0), s.architecture.name))
            ),
            unpriced=tuple(summary for summary in summaries if summary.monthly_cents is None),
        )

    async def security_summary(self, actor: ActorContext) -> SecuritySummary:
        require_read(actor)
        summaries = await self._summaries(actor, ArchitectureFilter())
        by_id = {summary.architecture.id: summary.architecture for summary in summaries}
        scanned = [summary for summary in summaries if summary.last_scan_at is not None]
        version_ids = [s.scanned_version_id for s in summaries if s.scanned_version_id is not None]
        rules = await self._evidence.top_rules(actor.org_id, version_ids, limit=TOP_RULES)
        waivers = await self._evidence.expiring_waivers(
            actor.org_id, until=utcnow() + WAIVER_WINDOW, architecture_ids=list(by_id)
        )
        return SecuritySummary(
            findings=_sum_findings(summaries),
            waived=sum(summary.waived for summary in summaries),
            scanned_architectures=len(scanned),
            unscanned_architectures=len(summaries) - len(scanned),
            by_architecture=tuple(sorted(summaries, key=_risk_order)),
            top_rules=tuple(rules),
            expiring_waivers=tuple(
                ExpiringWaiver(
                    architecture=by_id[waiver.architecture_id],
                    finding_id=waiver.finding_id,
                    rule_id=waiver.rule_id,
                    title=waiver.title,
                    severity=waiver.severity,
                    reason=waiver.reason,
                    expires_at=waiver.expires_at,
                )
                for waiver in waivers
                if waiver.architecture_id in by_id
            ),
        )

    async def cost_history(
        self, actor: ActorContext, *, project_id: UUID, architecture_id: UUID, limit: int | None
    ) -> CostHistory:
        require_read(actor)
        ensure_project_visible(actor, project_id)
        size = max(1, min(limit or HISTORY_DEFAULT, HISTORY_MAX))
        versions = await self._versions.recent(actor.org_id, architecture_id, limit=size)
        totals = await self._evidence.version_totals(
            actor.org_id, architecture_id, [version.id for version in versions]
        )
        points = [CostPoint(version=version, total_cents=totals.get(version.id)) for version in versions]
        points.sort(key=lambda point: point.version.seq)
        return CostHistory(currency=CURRENCY, points=tuple(points))

    # --- the one summary pass ------------------------------------------------------------------

    async def _summaries(self, actor: ActorContext, flt: ArchitectureFilter) -> list[ArchitectureSummary]:
        entries = [
            entry
            for entry in await self._directory.architectures(actor.org_id, project_ids=actor.project_ids)
            if flt.matches(entry)
        ]
        if not entries:
            return []
        ids = [entry.id for entry in entries]
        latest = await self._versions.latest(actor.org_id, ids)
        estimates = await self._evidence.latest_estimates(actor.org_id, ids)
        scans = await self._evidence.latest_scans(actor.org_id, ids)
        running = await self._evidence.running_scans(actor.org_id, ids)
        proposals = await self._proposals.open_counts(actor.org_id, ids)
        sync = await self._sync.project_status(actor.org_id, [entry.project_id for entry in entries])
        result: list[ArchitectureSummary] = []
        for entry in entries:
            estimate = estimates.get(entry.id)
            scan = scans.get(entry.id)
            result.append(
                ArchitectureSummary(
                    architecture=entry,
                    latest_version=latest.get(entry.id),
                    monthly_cents=estimate.total_cents if estimate else None,
                    currency=estimate.currency if estimate else CURRENCY,
                    price_date=estimate.price_date if estimate else None,
                    cost_status=await self._cost_status(entry, estimate, scan),
                    by_category=dict(estimate.by_category) if estimate else {},
                    findings=_findings(scan),
                    waived=scan.waived if scan else 0,
                    last_scan_at=(scan.finished_at if scan else None),
                    last_run_status=scan.status if scan else None,
                    scanned_version_id=scan.version_id if scan else None,
                    open_proposals=proposals.get(entry.id, 0),
                    sync_status=sync.get(entry.project_id),
                    scanning_run_id=running.get(entry.id),
                )
            )
        return result

    async def _cost_status(
        self, entry: ArchitectureEntry, estimate: EstimateEntry | None, scan: ScanEntry | None
    ) -> CostStatus:
        if estimate is not None:
            return CostStatus.PRICED
        regions = await self._pricing.priced_regions(entry.provider)
        if regions is None:
            return CostStatus.UNSUPPORTED_PROVIDER
        if entry.region not in regions:
            return CostStatus.UNSUPPORTED_REGION
        if scan is None:
            return CostStatus.NOT_SCANNED
        return CostStatus.NO_ESTIMATE


def _findings(scan: ScanEntry | None) -> dict[str, int]:
    counts = {severity: (scan.open_by_severity.get(severity, 0) if scan else 0) for severity in SEVERITIES}
    counts["total"] = sum(counts[severity] for severity in SEVERITIES)
    return counts


def _sum_findings(summaries: Iterable[ArchitectureSummary]) -> dict[str, int]:
    total = dict.fromkeys((*SEVERITIES, "total"), 0)
    for summary in summaries:
        for key in total:
            total[key] += summary.findings.get(key, 0)
    return total


def _breakdown(
    summaries: Iterable[ArchitectureSummary], key: Callable[[ArchitectureSummary], tuple[str, str]]
) -> tuple[Breakdown, ...]:
    cents: dict[str, int] = defaultdict(int)
    counts: dict[str, int] = defaultdict(int)
    labels: dict[str, str] = {}
    for summary in summaries:
        group, label = key(summary)
        cents[group] += summary.monthly_cents or 0
        counts[group] += 1
        labels[group] = label
    return tuple(
        Breakdown(key=group, label=labels[group], monthly_cents=total, architectures=counts[group])
        for group, total in sorted(cents.items(), key=lambda item: (-item[1], labels[item[0]]))
    )


def _risk_order(summary: ArchitectureSummary) -> tuple[int, ...]:
    """Most critical first, then high, … then by name (stable)."""
    return (*(-summary.findings.get(severity, 0) for severity in SEVERITIES), 0)


__all__ = ["ArchitectureFilter", "InsightsService"]
