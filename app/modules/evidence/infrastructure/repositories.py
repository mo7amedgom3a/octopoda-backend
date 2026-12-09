"""SQL implementations of the evidence repository ports.

Append-only means exactly that for evidence rows: the only updates are ``superseded_by`` (a display
pointer), finding status/last-seen fields, and run/step state. Cost estimates and their lines are
never changed after insertion.
"""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.evidence.domain.entities import (
    CostEstimate,
    CostLine,
    Evidence,
    EvidenceTarget,
    Finding,
    FindingWaiver,
    Run,
    RunStep,
    ScanPolicy,
    VersionWatch,
)
from app.modules.evidence.domain.value_objects import (
    EvidenceType,
    FindingStatus,
    RunStatus,
    Tool,
)
from app.modules.evidence.infrastructure.models import (
    CostEstimateRow,
    CostLineRow,
    EvidenceRow,
    EvidenceTargetRow,
    FindingRow,
    FindingWaiverRow,
    RunRow,
    RunStepRow,
    ScanPolicyRow,
    VersionWatchRow,
)
from app.shared.pagination import CursorKey
from app.shared.vocabulary import Severity

_TERMINAL_RUNS = (RunStatus.PASSED, RunStatus.FAILED, RunStatus.ERROR, RunStatus.CANCELLED)
_ACTIVE_RUNS = (RunStatus.QUEUED, RunStatus.RUNNING)
#: ``pg_try_advisory_xact_lock`` key of the auto-scan sweeper (any constant unique to it).
AUTO_SCAN_LOCK = 0x0C70_5CA2


class SqlRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, run_id: UUID) -> Run | None:
        row = await self._session.scalar(sa.select(RunRow).where(RunRow.id == run_id).limit(1))
        return to_entity(Run, row) if row is not None else None

    async def insert(self, run: Run) -> Run:
        self._session.add(to_row(run, RunRow))
        await self._session.flush()
        return run

    async def update(self, run: Run) -> None:
        values = to_values(run, RunRow)
        values.pop("id", None)
        await self._session.execute(sa.update(RunRow).where(RunRow.id == run.id).values(**values))

    async def latest(
        self, org_id: UUID, architecture_id: UUID, *, completed_only: bool = False
    ) -> Run | None:
        stmt = sa.select(RunRow).where(RunRow.org_id == org_id, RunRow.architecture_id == architecture_id)
        if completed_only:
            stmt = stmt.where(RunRow.status.in_(_TERMINAL_RUNS))
        stmt = stmt.order_by(RunRow.created_at.desc(), RunRow.id.desc()).limit(1)
        row = await self._session.scalar(stmt)
        return to_entity(Run, row) if row is not None else None

    async def latest_for_version(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> Run | None:
        row = await self._session.scalar(
            sa.select(RunRow)
            .where(
                RunRow.org_id == org_id,
                RunRow.architecture_id == architecture_id,
                RunRow.version_id == version_id,
                RunRow.status.in_(_TERMINAL_RUNS),
            )
            .order_by(RunRow.created_at.desc(), RunRow.id.desc())
            .limit(1)
        )
        return to_entity(Run, row) if row is not None else None

    async def exists_for_version(self, org_id: UUID, version_id: UUID) -> bool:
        found = await self._session.scalar(
            sa.select(RunRow.id).where(RunRow.org_id == org_id, RunRow.version_id == version_id).limit(1)
        )
        return found is not None

    async def has_active(self, org_id: UUID, architecture_id: UUID) -> bool:
        found = await self._session.scalar(
            sa.select(RunRow.id)
            .where(
                RunRow.org_id == org_id,
                RunRow.architecture_id == architecture_id,
                RunRow.version_id.is_not(None),
                RunRow.status.in_(_ACTIVE_RUNS),
            )
            .limit(1)
        )
        return found is not None


class SqlRunStepRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ensure(self, steps: Sequence[RunStep]) -> list[RunStep]:
        if steps:
            await self._session.execute(
                insert(RunStepRow)
                .values([to_values(step, RunStepRow) for step in steps])
                .on_conflict_do_nothing(index_elements=["run_id", "name", "attempt"])
            )
        return await self.list_for_run(steps[0].run_id) if steps else []

    async def list_for_run(self, run_id: UUID) -> list[RunStep]:
        rows = (
            await self._session.scalars(
                sa.select(RunStepRow)
                .where(RunStepRow.run_id == run_id)
                .order_by(RunStepRow.created_at, RunStepRow.name)
            )
        ).all()
        return [to_entity(RunStep, row) for row in rows]

    async def update(self, step: RunStep) -> None:
        values = to_values(step, RunStepRow)
        values.pop("id", None)
        await self._session.execute(sa.update(RunStepRow).where(RunStepRow.id == step.id).values(**values))


class SqlEvidenceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_if_absent(self, record: Evidence) -> tuple[Evidence, bool]:
        inserted = await self._session.scalar(
            insert(EvidenceRow)
            .values(to_values(record, EvidenceRow))
            .on_conflict_do_nothing(index_elements=["org_id", "idempotency_key"])
            .returning(EvidenceRow.id)
        )
        if inserted is not None:
            return record, True
        existing = await self._session.scalar(
            sa.select(EvidenceRow)
            .where(
                EvidenceRow.org_id == record.org_id,
                EvidenceRow.idempotency_key == record.idempotency_key,
            )
            .limit(1)
        )
        if existing is None:  # pragma: no cover - impossible after a conflict
            raise RuntimeError("evidence row conflicted but disappeared")
        return to_entity(Evidence, existing), False

    async def get(self, evidence_id: UUID) -> Evidence | None:
        row = await self._session.scalar(sa.select(EvidenceRow).where(EvidenceRow.id == evidence_id).limit(1))
        return to_entity(Evidence, row) if row is not None else None

    async def list_for_run(self, run_id: UUID) -> list[Evidence]:
        rows = (
            await self._session.scalars(
                sa.select(EvidenceRow)
                .where(EvidenceRow.run_id == run_id)
                .order_by(EvidenceRow.created_at, EvidenceRow.id)
            )
        ).all()
        return [to_entity(Evidence, row) for row in rows]

    async def latest_for_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, type: EvidenceType
    ) -> Evidence | None:
        row = await self._session.scalar(
            sa.select(EvidenceRow)
            .where(
                EvidenceRow.org_id == org_id,
                EvidenceRow.architecture_id == architecture_id,
                EvidenceRow.version_id == version_id,
                EvidenceRow.type == type,
            )
            .order_by(EvidenceRow.observed_at.desc(), EvidenceRow.id.desc())
            .limit(1)
        )
        return to_entity(Evidence, row) if row is not None else None

    async def supersede(self, old_id: UUID, new_id: UUID) -> None:
        await self._session.execute(
            sa.update(EvidenceRow)
            .where(EvidenceRow.id == old_id, EvidenceRow.superseded_by.is_(None))
            .values(superseded_by=new_id)
        )


class SqlEvidenceTargetRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_many(self, targets: Sequence[EvidenceTarget]) -> None:
        if not targets:
            return
        await self._session.execute(
            insert(EvidenceTargetRow)
            .values([to_values(target, EvidenceTargetRow) for target in targets])
            .on_conflict_do_nothing()
        )


def _severity_rank() -> sa.Case[int]:
    return sa.case(
        {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}, value=FindingRow.severity, else_=5
    )


class SqlFindingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, finding_id: UUID) -> Finding | None:
        row = await self._session.scalar(sa.select(FindingRow).where(FindingRow.id == finding_id).limit(1))
        return to_entity(Finding, row) if row is not None else None

    async def update(self, finding: Finding) -> None:
        values = to_values(finding, FindingRow)
        values.pop("id", None)
        await self._session.execute(sa.update(FindingRow).where(FindingRow.id == finding.id).values(**values))

    async def refresh_waivers(self, org_id: UUID, at: datetime) -> None:
        active = sa.select(FindingWaiverRow.fingerprint).where(
            FindingWaiverRow.org_id == org_id,
            FindingWaiverRow.revoked_at.is_(None),
            sa.or_(
                FindingWaiverRow.expires_at.is_(None),
                FindingWaiverRow.expires_at > at,
            ),
        )
        await self._session.execute(
            sa.update(FindingRow)
            .where(
                FindingRow.org_id == org_id,
                FindingRow.status == FindingStatus.OPEN,
                FindingRow.fingerprint.in_(active),
            )
            .values(status=FindingStatus.WAIVED)
        )
        await self._session.execute(
            sa.update(FindingRow)
            .where(
                FindingRow.org_id == org_id,
                FindingRow.status == FindingStatus.WAIVED,
                FindingRow.fingerprint.not_in(active),
            )
            .values(status=FindingStatus.OPEN)
        )

    async def live_for_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, limit: int
    ) -> list[Finding]:
        rows = await self._session.scalars(
            sa.select(FindingRow)
            .where(
                FindingRow.org_id == org_id,
                FindingRow.architecture_id == architecture_id,
                FindingRow.version_id == version_id,
                FindingRow.status.in_((FindingStatus.OPEN, FindingStatus.WAIVED)),
            )
            .order_by(_severity_rank(), FindingRow.rule_id, FindingRow.id)
            .limit(limit)
        )
        return [to_entity(Finding, row) for row in rows.all()]

    async def for_run(self, org_id: UUID, run_id: UUID, *, limit: int) -> list[Finding]:
        severity_rank = _severity_rank()
        rows = await self._session.scalars(
            sa.select(FindingRow)
            .where(FindingRow.org_id == org_id, FindingRow.run_id == run_id)
            .order_by(severity_rank, FindingRow.rule_id, FindingRow.id)
            .limit(limit)
        )
        return [to_entity(Finding, row) for row in rows.all()]

    async def upsert(self, finding: Finding) -> Finding:
        values = to_values(finding, FindingRow)
        stmt = insert(FindingRow).values(values)
        refresh = {
            column: stmt.excluded[column]
            for column in (
                "evidence_id",
                "run_id",
                "severity",
                "component_id",
                "connection_id",
                "title",
                "message",
                "frameworks",
                "file",
                "line",
                "fix",
                "status",
                "last_seen_at",
            )
        }
        finding_id = await self._session.scalar(
            stmt.on_conflict_do_update(
                index_elements=["org_id", "version_id", "fingerprint"], set_=refresh
            ).returning(FindingRow.id)
        )
        if finding_id is None:  # pragma: no cover - a nullable version id cannot conflict
            finding_id = finding.id
        stored = await self._session.scalar(sa.select(FindingRow).where(FindingRow.id == finding_id).limit(1))
        if stored is None:  # pragma: no cover - the returning row must exist
            raise RuntimeError("finding upsert returned no row")
        return to_entity(Finding, stored)

    async def existing_evidence_id(self, org_id: UUID, version_id: UUID, fingerprint: str) -> UUID | None:
        return await self._session.scalar(
            sa.select(FindingRow.evidence_id)
            .where(
                FindingRow.org_id == org_id,
                FindingRow.version_id == version_id,
                FindingRow.fingerprint == fingerprint,
            )
            .limit(1)
        )

    async def find(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        severity: Severity | None,
        status: FindingStatus,
        after: CursorKey | None,
        limit: int,
    ) -> list[Finding]:
        stmt = sa.select(FindingRow).where(
            FindingRow.org_id == org_id,
            FindingRow.architecture_id == architecture_id,
            FindingRow.version_id == version_id,
            FindingRow.status == status,
        )
        if severity is not None:
            stmt = stmt.where(FindingRow.severity == severity)
        if after is not None:
            stmt = stmt.where(sa.tuple_(FindingRow.created_at, FindingRow.id) < sa.tuple_(after[0], after[1]))
        stmt = stmt.order_by(FindingRow.created_at.desc(), FindingRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(Finding, row) for row in rows]

    async def summary(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, status: FindingStatus
    ) -> dict[str, int]:
        rows = (
            await self._session.execute(
                sa.select(FindingRow.severity, sa.func.count())
                .where(
                    FindingRow.org_id == org_id,
                    FindingRow.architecture_id == architecture_id,
                    FindingRow.version_id == version_id,
                    FindingRow.status == status,
                )
                .group_by(FindingRow.severity)
            )
        ).all()
        summary: dict[str, int] = {severity.value: 0 for severity in Severity}
        for severity, count in rows:
            summary[str(severity)] = int(count)
        summary["total"] = sum(summary[severity.value] for severity in Severity)
        summary["unmapped"] = int(
            await self._session.scalar(
                sa.select(sa.func.count()).where(
                    FindingRow.org_id == org_id,
                    FindingRow.architecture_id == architecture_id,
                    FindingRow.version_id == version_id,
                    FindingRow.status == status,
                    FindingRow.component_id.is_(None),
                    FindingRow.connection_id.is_(None),
                )
            )
            or 0
        )
        summary["orphaned"] = int(
            await self._session.scalar(
                sa.select(sa.func.count()).where(
                    FindingRow.org_id == org_id,
                    FindingRow.architecture_id == architecture_id,
                    FindingRow.version_id == version_id,
                    FindingRow.status == status,
                    FindingRow.orphaned_at.is_not(None),
                )
            )
            or 0
        )
        return summary

    async def mark_orphans(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        component_ids: frozenset[UUID],
        connection_ids: frozenset[UUID],
        at: datetime,
    ) -> tuple[int, int]:
        gone = sa.or_(
            sa.and_(FindingRow.component_id.is_not(None), FindingRow.component_id.not_in(component_ids)),
            sa.and_(FindingRow.connection_id.is_not(None), FindingRow.connection_id.not_in(connection_ids)),
        )
        scope = (FindingRow.org_id == org_id, FindingRow.architecture_id == architecture_id)
        orphaned = await self._session.execute(
            sa.update(FindingRow).where(*scope, FindingRow.orphaned_at.is_(None), gone).values(orphaned_at=at)
        )
        restored = await self._session.execute(
            sa.update(FindingRow)
            .where(*scope, FindingRow.orphaned_at.is_not(None), sa.not_(gone))
            .values(orphaned_at=None)
        )
        # Evidence rows follow their findings: orphaned while every finding on them is orphaned.
        live_evidence = sa.select(FindingRow.evidence_id).where(*scope, FindingRow.orphaned_at.is_(None))
        orphan_evidence = sa.select(FindingRow.evidence_id).where(*scope, FindingRow.orphaned_at.is_not(None))
        await self._session.execute(
            sa.update(EvidenceRow)
            .where(
                EvidenceRow.org_id == org_id,
                EvidenceRow.orphaned_at.is_(None),
                EvidenceRow.id.in_(orphan_evidence),
                EvidenceRow.id.not_in(live_evidence),
            )
            .values(orphaned_at=at)
        )
        await self._session.execute(
            sa.update(EvidenceRow)
            .where(
                EvidenceRow.org_id == org_id,
                EvidenceRow.orphaned_at.is_not(None),
                EvidenceRow.id.in_(live_evidence),
            )
            .values(orphaned_at=None)
        )
        return int(getattr(orphaned, "rowcount", 0) or 0), int(getattr(restored, "rowcount", 0) or 0)

    async def mark_absent_fixed(
        self, org_id: UUID, version_id: UUID, fingerprints: set[str], *, tool: Tool
    ) -> int:
        stmt = sa.update(FindingRow).where(
            FindingRow.org_id == org_id,
            FindingRow.version_id == version_id,
            FindingRow.tool == tool,
            FindingRow.status == FindingStatus.OPEN,
        )
        if fingerprints:
            stmt = stmt.where(FindingRow.fingerprint.not_in(fingerprints))
        result = await self._session.execute(stmt.values(status=FindingStatus.FIXED))
        return int(result.rowcount or 0)  # type: ignore[attr-defined]  # Result has rowcount


class SqlCostEstimateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, estimate: CostEstimate, lines: Sequence[CostLine]) -> None:
        self._session.add(to_row(estimate, CostEstimateRow))
        if lines:
            await self._session.flush()  # the estimate id is needed by the lines
            self._session.add_all([to_row(line, CostLineRow) for line in lines])
        await self._session.flush()

    async def get_by_evidence(self, evidence_id: UUID) -> CostEstimate | None:
        row = await self._session.scalar(
            sa.select(CostEstimateRow)
            .where(CostEstimateRow.evidence_id == evidence_id)
            .order_by(CostEstimateRow.created_at.desc())
            .limit(1)
        )
        return to_entity(CostEstimate, row) if row is not None else None

    async def latest(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID | None
    ) -> CostEstimate | None:
        stmt = sa.select(CostEstimateRow).where(
            CostEstimateRow.org_id == org_id,
            CostEstimateRow.architecture_id == architecture_id,
        )
        if version_id is not None:
            stmt = stmt.where(CostEstimateRow.version_id == version_id)
        stmt = stmt.order_by(CostEstimateRow.created_at.desc(), CostEstimateRow.id.desc()).limit(1)
        row = await self._session.scalar(stmt)
        return to_entity(CostEstimate, row) if row is not None else None

    async def lines_for(self, estimate_id: UUID) -> list[CostLine]:
        rows = (
            await self._session.scalars(
                sa.select(CostLineRow)
                .where(CostLineRow.estimate_id == estimate_id)
                .order_by(CostLineRow.monthly_cents.desc(), CostLineRow.id)
            )
        ).all()
        return [to_entity(CostLine, row) for row in rows]


class SqlFindingWaiverRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, waiver: FindingWaiver) -> FindingWaiver:
        self._session.add(to_row(waiver, FindingWaiverRow))
        await self._session.flush()
        return waiver

    async def active(self, org_id: UUID, fingerprint: str, *, at: datetime) -> FindingWaiver | None:
        row = await self._session.scalar(
            sa.select(FindingWaiverRow)
            .where(
                FindingWaiverRow.org_id == org_id,
                FindingWaiverRow.fingerprint == fingerprint,
                FindingWaiverRow.revoked_at.is_(None),
                sa.or_(
                    FindingWaiverRow.expires_at.is_(None),
                    FindingWaiverRow.expires_at > at,
                ),
            )
            .order_by(FindingWaiverRow.created_at.desc())
            .limit(1)
        )
        return to_entity(FindingWaiver, row) if row is not None else None

    async def active_for_fingerprints(
        self, org_id: UUID, fingerprints: Sequence[str], *, at: datetime
    ) -> dict[str, FindingWaiver]:
        if not fingerprints:
            return {}
        rows = (
            await self._session.scalars(
                sa.select(FindingWaiverRow)
                .where(
                    FindingWaiverRow.org_id == org_id,
                    FindingWaiverRow.fingerprint.in_(fingerprints),
                    FindingWaiverRow.revoked_at.is_(None),
                    sa.or_(
                        FindingWaiverRow.expires_at.is_(None),
                        FindingWaiverRow.expires_at > at,
                    ),
                )
                .order_by(FindingWaiverRow.created_at.desc())
            )
        ).all()
        result: dict[str, FindingWaiver] = {}
        for row in rows:
            result.setdefault(row.fingerprint, to_entity(FindingWaiver, row))
        return result

    async def revoke(self, waiver_id: UUID, *, at: datetime) -> None:
        await self._session.execute(
            sa.update(FindingWaiverRow)
            .where(FindingWaiverRow.id == waiver_id, FindingWaiverRow.revoked_at.is_(None))
            .values(revoked_at=at)
        )


__all__ = [
    "SqlCostEstimateRepository",
    "SqlEvidenceRepository",
    "SqlEvidenceTargetRepository",
    "SqlFindingRepository",
    "SqlFindingWaiverRepository",
    "SqlRunRepository",
    "SqlRunStepRepository",
]


class SqlScanPolicyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, org_id: UUID, project_id: UUID) -> ScanPolicy | None:
        row = await self._session.scalar(
            sa.select(ScanPolicyRow)
            .where(ScanPolicyRow.org_id == org_id, ScanPolicyRow.project_id == project_id)
            .limit(1)
        )
        return to_entity(ScanPolicy, row) if row is not None else None

    async def upsert(self, policy: ScanPolicy) -> ScanPolicy:
        values = to_values(policy, ScanPolicyRow)
        stmt = insert(ScanPolicyRow).values(values)
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=["org_id", "project_id"],
                set_={
                    "auto_scan": stmt.excluded.auto_scan,
                    "updated_by": stmt.excluded.updated_by,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
        )
        stored = await self.get(policy.org_id, policy.project_id)
        if stored is None:  # pragma: no cover - the upsert must leave a row
            raise RuntimeError("scan policy upsert returned no row")
        return stored

    async def auto_scan_projects(self, project_ids: Sequence[UUID]) -> set[UUID]:
        """Auto-scan is on unless the project saved a policy that turned it off."""
        if not project_ids:
            return set()
        opted_out = await self._session.scalars(
            sa.select(ScanPolicyRow.project_id).where(
                ScanPolicyRow.project_id.in_(list(project_ids)), ScanPolicyRow.auto_scan.is_(False)
            )
        )
        return set(project_ids) - set(opted_out.all())


class SqlVersionWatchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def try_lock(self) -> bool:
        locked = await self._session.scalar(
            sa.select(sa.func.pg_try_advisory_xact_lock(sa.literal(AUTO_SCAN_LOCK, sa.BigInteger())))
        )
        return bool(locked)

    async def get_many(self, architecture_ids: Sequence[UUID]) -> dict[UUID, VersionWatch]:
        if not architecture_ids:
            return {}
        rows = await self._session.scalars(
            sa.select(VersionWatchRow).where(VersionWatchRow.architecture_id.in_(list(architecture_ids)))
        )
        return {row.architecture_id: to_entity(VersionWatch, row) for row in rows.all()}

    async def upsert(self, watch: VersionWatch) -> None:
        values = to_values(watch, VersionWatchRow)
        stmt = insert(VersionWatchRow).values(values)
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=["architecture_id"],
                set_={
                    column: stmt.excluded[column]
                    for column in ("last_version_id", "scan_pending", "run_id", "processed_at")
                },
            )
        )
