"""Postgres repositories: import jobs (and, later, export jobs) plus the outbox progress log.

The tables store data only (no FKs/defaults): ordering, idempotency and status are enforced here and
in the application service.
"""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row
from app.core.events.models import OutboxEventRow
from app.core.ids import IdPrefix, encode
from app.modules.terraform.domain.entities import ExportJob, ImportJob, TerraformPlan
from app.modules.terraform.domain.generation_spec import PlanStatus
from app.modules.terraform.infrastructure import models as m
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey

_IMPORT_AGGREGATE = "import_job"


class SqlImportJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, job: ImportJob) -> ImportJob | None:
        """Insert, or return ``None`` when the idempotency key already exists (a replay race)."""
        try:
            self._session.add(to_row(job, m.ImportJobRow))
            await self._session.flush()
        except IntegrityError:
            await self._session.rollback()
            return None
        return job

    async def get(self, job_id: UUID) -> ImportJob | None:
        row = await self._session.scalar(
            sa.select(m.ImportJobRow).where(m.ImportJobRow.id == job_id).limit(1)
        )
        return to_entity(ImportJob, row) if row is not None else None

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> ImportJob | None:
        row = await self._session.scalar(
            sa.select(m.ImportJobRow)
            .where(m.ImportJobRow.org_id == org_id, m.ImportJobRow.idempotency_key == idempotency_key)
            .limit(1)
        )
        return to_entity(ImportJob, row) if row is not None else None

    async def update(self, job: ImportJob) -> ImportJob:
        await self._session.execute(
            sa.update(m.ImportJobRow).where(m.ImportJobRow.id == job.id).values(_values(job))
        )
        await self._session.flush()
        return job

    async def find(
        self, org_id: UUID, architecture_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[ImportJob]:
        stmt = sa.select(m.ImportJobRow).where(
            m.ImportJobRow.org_id == org_id,
            m.ImportJobRow.architecture_id == architecture_id,
        )
        if after is not None:
            stmt = stmt.where(
                sa.tuple_(m.ImportJobRow.created_at, m.ImportJobRow.id) < sa.tuple_(after[0], after[1])
            )
        stmt = stmt.order_by(m.ImportJobRow.created_at.desc(), m.ImportJobRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(ImportJob, row) for row in rows]

    async def write_progress(self, job: ImportJob, *, step: str, percent: int) -> None:
        """One outbox row per step: the relay publishes it and `/logs` reads the same rows."""
        await self.write_event(
            job,
            "job.progress",
            {"jobId": _public(job.id), "step": step, "percent": percent, "status": job.status.value},
        )

    async def write_event(self, job: ImportJob, event_type: str, payload: dict[str, object]) -> None:
        row = OutboxEventRow(
            org_id=job.org_id,
            event_type=event_type,
            aggregate_type=_IMPORT_AGGREGATE,
            aggregate_id=job.id,
            architecture_id=job.architecture_id,
            revision=None,
            payload=payload,
            occurred_at=_now(),
            published_at=None,
            attempts=0,
            last_error=None,
        )
        self._session.add(row)
        await self._session.flush()

    async def progress(
        self, org_id: UUID, job_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[tuple[datetime, UUID, str, dict[str, object]]]:
        stmt = sa.select(OutboxEventRow).where(
            OutboxEventRow.org_id == org_id,
            OutboxEventRow.aggregate_type == _IMPORT_AGGREGATE,
            OutboxEventRow.aggregate_id == job_id,
        )
        if after is not None:
            stmt = stmt.where(
                sa.tuple_(OutboxEventRow.occurred_at, OutboxEventRow.id) > sa.tuple_(after[0], after[1])
            )
        stmt = stmt.order_by(OutboxEventRow.occurred_at, OutboxEventRow.id).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [(row.occurred_at, row.id, row.event_type, dict(row.payload or {})) for row in rows]


def _values(job: ImportJob) -> dict[str, object]:
    applied = to_row(job, m.ImportJobRow)
    return {
        column.key: getattr(applied, column.key)
        for column in m.ImportJobRow.__table__.columns
        if column.key != "id"
    }


def _public(job_id: UUID) -> str:
    return encode(IdPrefix.IMPORT, job_id)


def _now() -> datetime:
    return utcnow()


class SqlExportJobRepository:
    """Export jobs (Phase C). Kept beside the import repository: one schema, one mapper."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, job: ExportJob) -> ExportJob:
        self._session.add(to_row(job, m.ExportJobRow))
        await self._session.flush()
        return job

    async def get(self, job_id: UUID) -> ExportJob | None:
        row = await self._session.scalar(
            sa.select(m.ExportJobRow).where(m.ExportJobRow.id == job_id).limit(1)
        )
        return to_entity(ExportJob, row) if row is not None else None

    async def update(self, job: ExportJob) -> ExportJob:
        await self._session.execute(
            sa.update(m.ExportJobRow)
            .where(m.ExportJobRow.id == job.id)
            .values(
                status=job.status,
                bundle_uri=job.bundle_uri,
                bundle_hash=job.bundle_hash,
                diagnostics=job.diagnostics,
                workflow_id=job.workflow_id,
                finished_at=job.finished_at,
            )
        )
        await self._session.flush()
        return job

    async def write_event(self, job: ExportJob, event_type: str, payload: dict[str, object]) -> None:
        self._session.add(
            OutboxEventRow(
                org_id=job.org_id,
                event_type=event_type,
                aggregate_type="export_job",
                aggregate_id=job.id,
                architecture_id=job.architecture_id,
                revision=None,
                payload=payload,
                occurred_at=_now(),
                published_at=None,
                attempts=0,
                last_error=None,
            )
        )
        await self._session.flush()

    async def find_for_version(self, org_id: UUID, version_id: UUID, target: str) -> ExportJob | None:
        row = await self._session.scalar(
            sa.select(m.ExportJobRow)
            .where(
                m.ExportJobRow.org_id == org_id,
                m.ExportJobRow.version_id == version_id,
                m.ExportJobRow.target == target,
            )
            .order_by(m.ExportJobRow.created_at.desc())
            .limit(1)
        )
        return to_entity(ExportJob, row) if row is not None else None

    async def find(
        self, org_id: UUID, architecture_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[ExportJob]:
        stmt = sa.select(m.ExportJobRow).where(
            m.ExportJobRow.org_id == org_id,
            m.ExportJobRow.architecture_id == architecture_id,
        )
        if after is not None:
            stmt = stmt.where(
                sa.tuple_(m.ExportJobRow.created_at, m.ExportJobRow.id) < sa.tuple_(after[0], after[1])
            )
        stmt = stmt.order_by(m.ExportJobRow.created_at.desc(), m.ExportJobRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(ExportJob, row) for row in rows]


__all__ = ["SqlExportJobRepository", "SqlImportJobRepository"]


_OPEN = (PlanStatus.DRAFT, PlanStatus.APPROVED)


class SqlTerraformPlanRepository:
    """Generation plans. "At most one approved plan per architecture" is kept by the service,
    which supersedes the others in the same transaction as an approval."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, plan: TerraformPlan) -> TerraformPlan:
        self._session.add(to_row(plan, m.TerraformPlanRow))
        await self._session.flush()
        return plan

    async def get(self, org_id: UUID, plan_id: UUID) -> TerraformPlan | None:
        row = await self._session.scalar(
            sa.select(m.TerraformPlanRow).where(
                m.TerraformPlanRow.org_id == org_id, m.TerraformPlanRow.id == plan_id
            )
        )
        return to_entity(TerraformPlan, row) if row is not None else None

    async def update(self, plan: TerraformPlan) -> TerraformPlan:
        plan.updated_at = utcnow()
        applied = to_row(plan, m.TerraformPlanRow)
        values = {
            column.key: getattr(applied, column.key)
            for column in m.TerraformPlanRow.__table__.columns
            if column.key not in {"id", "org_id", "created_at"}
        }
        await self._session.execute(
            sa.update(m.TerraformPlanRow)
            .where(m.TerraformPlanRow.org_id == plan.org_id, m.TerraformPlanRow.id == plan.id)
            .values(values)
        )
        await self._session.flush()
        return plan

    async def latest(self, org_id: UUID, architecture_id: UUID) -> TerraformPlan | None:
        return await self._first(org_id, architecture_id, _OPEN)

    async def approved(self, org_id: UUID, architecture_id: UUID) -> TerraformPlan | None:
        return await self._first(org_id, architecture_id, (PlanStatus.APPROVED,))

    async def supersede_others(
        self, org_id: UUID, architecture_id: UUID, keep: UUID, *, drafts_only: bool = False
    ) -> int:
        statuses = (PlanStatus.DRAFT,) if drafts_only else _OPEN
        result = await self._session.execute(
            sa.update(m.TerraformPlanRow)
            .where(
                m.TerraformPlanRow.org_id == org_id,
                m.TerraformPlanRow.architecture_id == architecture_id,
                m.TerraformPlanRow.id != keep,
                m.TerraformPlanRow.status.in_(statuses),
            )
            .values(status=PlanStatus.SUPERSEDED, updated_at=utcnow())
        )
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    async def find(self, org_id: UUID, architecture_id: UUID, *, limit: int) -> list[TerraformPlan]:
        rows = await self._session.scalars(
            sa.select(m.TerraformPlanRow)
            .where(
                m.TerraformPlanRow.org_id == org_id,
                m.TerraformPlanRow.architecture_id == architecture_id,
            )
            .order_by(m.TerraformPlanRow.created_at.desc(), m.TerraformPlanRow.id.desc())
            .limit(limit)
        )
        return [to_entity(TerraformPlan, row) for row in rows]

    async def _first(
        self, org_id: UUID, architecture_id: UUID, statuses: tuple[PlanStatus, ...]
    ) -> TerraformPlan | None:
        row = await self._session.scalar(
            sa.select(m.TerraformPlanRow)
            .where(
                m.TerraformPlanRow.org_id == org_id,
                m.TerraformPlanRow.architecture_id == architecture_id,
                m.TerraformPlanRow.status.in_(statuses),
            )
            .order_by(m.TerraformPlanRow.created_at.desc(), m.TerraformPlanRow.id.desc())
            .limit(1)
        )
        return to_entity(TerraformPlan, row) if row is not None else None
