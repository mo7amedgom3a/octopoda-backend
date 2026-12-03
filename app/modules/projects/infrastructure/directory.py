"""``ProjectsDirectory``: org-wide architecture listing in one query (insights dashboards)."""

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.projects.infrastructure.models import ArchitectureRow, ProjectRow
from app.modules.projects.ports.inbound import ArchitectureListingDTO


class SqlProjectsDirectory:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def org_architectures(
        self, org_id: UUID, *, project_ids: Sequence[UUID] | None, include_archived: bool = False
    ) -> list[ArchitectureListingDTO]:
        stmt = (
            sa.select(ArchitectureRow, ProjectRow.name, ProjectRow.archived_at)
            .join(ProjectRow, ProjectRow.id == ArchitectureRow.project_id)
            .where(ArchitectureRow.org_id == org_id, ProjectRow.org_id == org_id)
        )
        if project_ids is not None:
            stmt = stmt.where(ArchitectureRow.project_id.in_(list(project_ids)))
        if not include_archived:
            stmt = stmt.where(ArchitectureRow.archived_at.is_(None), ProjectRow.archived_at.is_(None))
        stmt = stmt.order_by(ProjectRow.name, ArchitectureRow.name, ArchitectureRow.id)
        rows = (await self._session.execute(stmt)).all()
        return [
            ArchitectureListingDTO(
                architecture_id=arc.id,
                project_id=arc.project_id,
                project_name=project_name,
                name=arc.name,
                provider=arc.provider,
                region=arc.region,
                environment=arc.environment,
                created_at=arc.created_at,
                archived=arc.archived_at is not None or project_archived is not None,
            )
            for arc, project_name, project_archived in rows
        ]

    async def project_count(self, org_id: UUID, *, project_ids: Sequence[UUID] | None) -> int:
        stmt = sa.select(sa.func.count()).where(ProjectRow.org_id == org_id, ProjectRow.archived_at.is_(None))
        if project_ids is not None:
            stmt = stmt.where(ProjectRow.id.in_(list(project_ids)))
        return int(await self._session.scalar(stmt) or 0)


__all__ = ["SqlProjectsDirectory"]
