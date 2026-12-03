"""``EvidenceStats``: org-wide estimate, findings and waiver aggregates in a few batched queries.

Every read is scoped by ``org_id`` and an explicit architecture or version list the caller
resolved; nothing here proves visibility on its own.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.evidence.domain.value_objects import FindingStatus, RunKind, RunStatus
from app.modules.evidence.infrastructure.models import (
    CostEstimateRow,
    CostLineRow,
    FindingRow,
    FindingWaiverRow,
    RunRow,
)
from app.modules.evidence.infrastructure.repositories import SqlFindingRepository
from app.modules.evidence.ports.inbound import (
    EstimateSummaryDTO,
    ExpiringWaiverDTO,
    RuleCountDTO,
    ScanSummaryDTO,
)
from app.shared.clock import utcnow
from app.shared.vocabulary import Severity

#: A queued/running scan older than this is treated as stuck, not "scanning".
RUNNING_SCAN_WINDOW = timedelta(hours=1)
_TERMINAL = (RunStatus.PASSED, RunStatus.FAILED, RunStatus.ERROR, RunStatus.CANCELLED)
_LIVE = (FindingStatus.OPEN, FindingStatus.WAIVED)


class SqlEvidenceStats:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def latest_estimates(
        self, org_id: UUID, architecture_ids: Sequence[UUID]
    ) -> dict[UUID, EstimateSummaryDTO]:
        if not architecture_ids:
            return {}
        estimates = (
            await self._session.scalars(
                sa.select(CostEstimateRow)
                .where(
                    CostEstimateRow.org_id == org_id,
                    CostEstimateRow.architecture_id.in_(list(architecture_ids)),
                )
                .ext(distinct_on(CostEstimateRow.architecture_id))
                .order_by(
                    CostEstimateRow.architecture_id,
                    CostEstimateRow.created_at.desc(),
                    CostEstimateRow.id.desc(),
                )
            )
        ).all()
        if not estimates:
            return {}
        category = sa.func.coalesce(CostLineRow.usage["category"].astext, "")
        lines = (
            await self._session.execute(
                sa.select(CostLineRow.estimate_id, category, sa.func.sum(CostLineRow.monthly_cents))
                .where(
                    CostLineRow.org_id == org_id,
                    CostLineRow.estimate_id.in_([row.id for row in estimates]),
                )
                .group_by(CostLineRow.estimate_id, category)
            )
        ).all()
        by_estimate: dict[UUID, dict[str, int]] = defaultdict(dict)
        for estimate_id, name, cents in lines:
            by_estimate[estimate_id][str(name or "other")] = int(cents or 0)
        return {
            row.architecture_id: EstimateSummaryDTO(
                architecture_id=row.architecture_id,
                version_id=row.version_id,
                total_cents=row.total_cents,
                currency=row.currency,
                price_date=row.price_date,
                created_at=row.created_at,
                by_category=by_estimate.get(row.id, {}),
            )
            for row in estimates
        }

    async def latest_scans(
        self, org_id: UUID, architecture_ids: Sequence[UUID]
    ) -> dict[UUID, ScanSummaryDTO]:
        if not architecture_ids:
            return {}
        # Waiver expiry is evaluated at read time, as the findings API does.
        await SqlFindingRepository(self._session).refresh_waivers(org_id, utcnow())
        runs = (
            await self._session.scalars(
                sa.select(RunRow)
                .where(
                    RunRow.org_id == org_id,
                    RunRow.architecture_id.in_(list(architecture_ids)),
                    RunRow.status.in_(_TERMINAL),
                )
                .ext(distinct_on(RunRow.architecture_id))
                .order_by(RunRow.architecture_id, RunRow.created_at.desc(), RunRow.id.desc())
            )
        ).all()
        version_ids = [run.version_id for run in runs if run.version_id is not None]
        counts: dict[tuple[UUID, UUID | None], dict[str, int]] = defaultdict(dict)
        if version_ids:
            rows = (
                await self._session.execute(
                    sa.select(
                        FindingRow.architecture_id,
                        FindingRow.version_id,
                        FindingRow.status,
                        FindingRow.severity,
                        sa.func.count(),
                    )
                    .where(
                        FindingRow.org_id == org_id,
                        FindingRow.version_id.in_(version_ids),
                        FindingRow.status.in_(_LIVE),
                    )
                    .group_by(
                        FindingRow.architecture_id,
                        FindingRow.version_id,
                        FindingRow.status,
                        FindingRow.severity,
                    )
                )
            ).all()
            for architecture_id, version_id, status, severity, count in rows:
                bucket = counts[(architecture_id, version_id)]
                key = "waived" if status == FindingStatus.WAIVED else str(severity)
                bucket[key] = bucket.get(key, 0) + int(count)
        result: dict[UUID, ScanSummaryDTO] = {}
        for run in runs:
            bucket = counts.get((run.architecture_id, run.version_id), {}) if run.version_id else {}
            result[run.architecture_id] = ScanSummaryDTO(
                architecture_id=run.architecture_id,
                run_id=run.id,
                version_id=run.version_id,
                status=str(run.status),
                finished_at=run.finished_at,
                open_by_severity={severity.value: bucket.get(severity.value, 0) for severity in Severity},
                waived=bucket.get("waived", 0),
            )
        return result

    async def top_rules(self, org_id: UUID, version_ids: Sequence[UUID], *, limit: int) -> list[RuleCountDTO]:
        if not version_ids:
            return []
        count = sa.func.count().label("n")
        rows = (
            await self._session.execute(
                sa.select(
                    FindingRow.rule_id,
                    FindingRow.tool,
                    FindingRow.severity,
                    sa.func.min(FindingRow.title),
                    count,
                    sa.func.count(sa.distinct(FindingRow.architecture_id)),
                )
                .where(
                    FindingRow.org_id == org_id,
                    FindingRow.version_id.in_(list(version_ids)),
                    FindingRow.status == FindingStatus.OPEN,
                )
                .group_by(FindingRow.rule_id, FindingRow.tool, FindingRow.severity)
                .order_by(count.desc(), FindingRow.rule_id)
                .limit(limit)
            )
        ).all()
        return [
            RuleCountDTO(
                rule_id=rule_id,
                tool=str(tool),
                severity=Severity(str(severity)),
                title=str(title),
                count=int(n),
                architectures=int(arcs),
            )
            for rule_id, tool, severity, title, n, arcs in rows
        ]

    async def expiring_waivers(
        self, org_id: UUID, *, until: datetime, architecture_ids: Sequence[UUID]
    ) -> list[ExpiringWaiverDTO]:
        now = utcnow()
        waivers = (
            await self._session.scalars(
                sa.select(FindingWaiverRow)
                .where(
                    FindingWaiverRow.org_id == org_id,
                    FindingWaiverRow.revoked_at.is_(None),
                    FindingWaiverRow.expires_at.is_not(None),
                    FindingWaiverRow.expires_at > now,
                    FindingWaiverRow.expires_at <= until,
                )
                .order_by(FindingWaiverRow.expires_at, FindingWaiverRow.id)
                .limit(50)
            )
        ).all()
        if not waivers:
            return []
        findings = (
            await self._session.scalars(
                sa.select(FindingRow)
                .where(
                    FindingRow.org_id == org_id,
                    FindingRow.fingerprint.in_([waiver.fingerprint for waiver in waivers]),
                    FindingRow.architecture_id.in_(list(architecture_ids)),
                )
                .ext(distinct_on(FindingRow.fingerprint))
                .order_by(FindingRow.fingerprint, FindingRow.last_seen_at.desc(), FindingRow.id.desc())
            )
        ).all()
        by_fingerprint = {finding.fingerprint: finding for finding in findings}
        result: list[ExpiringWaiverDTO] = []
        for waiver in waivers:
            finding = by_fingerprint.get(waiver.fingerprint)
            if finding is None or waiver.expires_at is None:
                continue  # a waiver on an architecture the caller cannot see
            result.append(
                ExpiringWaiverDTO(
                    reason=waiver.reason,
                    expires_at=waiver.expires_at,
                    finding_id=finding.id,
                    architecture_id=finding.architecture_id,
                    rule_id=finding.rule_id,
                    title=finding.title,
                    severity=Severity(str(finding.severity)),
                )
            )
        return result

    async def version_totals(
        self, org_id: UUID, architecture_id: UUID, version_ids: Sequence[UUID]
    ) -> dict[UUID, int]:
        if not version_ids:
            return {}
        rows = (
            await self._session.execute(
                sa.select(CostEstimateRow.version_id, CostEstimateRow.total_cents)
                .where(
                    CostEstimateRow.org_id == org_id,
                    CostEstimateRow.architecture_id == architecture_id,
                    CostEstimateRow.version_id.in_(list(version_ids)),
                )
                .ext(distinct_on(CostEstimateRow.version_id))
                .order_by(
                    CostEstimateRow.version_id,
                    CostEstimateRow.created_at.desc(),
                    CostEstimateRow.id.desc(),
                )
            )
        ).all()
        return {version_id: int(total) for version_id, total in rows if version_id is not None}

    async def running_scans(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, UUID]:
        if not architecture_ids:
            return {}
        rows = (
            await self._session.execute(
                sa.select(RunRow.architecture_id, RunRow.id)
                .where(
                    RunRow.org_id == org_id,
                    RunRow.architecture_id.in_(list(architecture_ids)),
                    RunRow.kind == RunKind.SCAN,
                    RunRow.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
                    RunRow.created_at >= utcnow() - RUNNING_SCAN_WINDOW,
                )
                .ext(distinct_on(RunRow.architecture_id))
                .order_by(RunRow.architecture_id, RunRow.created_at.desc(), RunRow.id.desc())
            )
        ).all()
        return {architecture_id: run_id for architecture_id, run_id in rows}


__all__ = ["SqlEvidenceStats"]
