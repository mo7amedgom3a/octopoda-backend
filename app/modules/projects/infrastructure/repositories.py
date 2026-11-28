"""SQL implementations of the projects repository ports.

One table each, no joins and no business rules: the service decides what a row may become, this
layer only reads and writes it. Keyset pagination orders by ``(created_at DESC, id DESC)`` so a
page boundary stays exact even when rows share a millisecond.
"""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.projects.domain.entities import Architecture, Project
from app.modules.projects.domain.repositories import ArchitectureFilter, ProjectFilter
from app.modules.projects.infrastructure.models import ArchitectureRow, ProjectRow
from app.shared.pagination import CursorKey


class SqlProjectRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, project_id: UUID) -> Project | None:
        row = await self._session.scalar(sa.select(ProjectRow).where(ProjectRow.id == project_id).limit(1))
        return to_entity(Project, row) if row is not None else None

    async def get_by_slug(self, org_id: UUID, slug: str) -> Project | None:
        row = await self._session.scalar(
            sa.select(ProjectRow).where(ProjectRow.org_id == org_id, ProjectRow.slug == slug).limit(1)
        )
        return to_entity(Project, row) if row is not None else None

    async def find(
        self, org_id: UUID, flt: ProjectFilter, *, after: CursorKey | None, limit: int
    ) -> list[Project]:
        stmt = sa.select(ProjectRow).where(ProjectRow.org_id == org_id)
        if not flt.include_archived:
            stmt = stmt.where(ProjectRow.archived_at.is_(None))
        if flt.project_ids is not None:
            stmt = stmt.where(ProjectRow.id.in_(flt.project_ids))
        if after is not None:
            stmt = stmt.where(sa.tuple_(ProjectRow.created_at, ProjectRow.id) < sa.tuple_(after[0], after[1]))
        stmt = stmt.order_by(ProjectRow.created_at.desc(), ProjectRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(Project, row) for row in rows]

    async def create(self, project: Project) -> Project:
        self._session.add(to_row(project, ProjectRow))
        await self._session.flush()
        return project

    async def update(self, project: Project) -> Project:
        await self._session.execute(
            sa.update(ProjectRow).where(ProjectRow.id == project.id).values(to_values(project, ProjectRow))
        )
        return project


class SqlArchitectureRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, architecture_id: UUID) -> Architecture | None:
        row = await self._session.scalar(
            sa.select(ArchitectureRow).where(ArchitectureRow.id == architecture_id).limit(1)
        )
        return to_entity(Architecture, row) if row is not None else None

    async def get_by_slug(self, project_id: UUID, slug: str) -> Architecture | None:
        row = await self._session.scalar(
            sa.select(ArchitectureRow)
            .where(ArchitectureRow.project_id == project_id, ArchitectureRow.slug == slug)
            .limit(1)
        )
        return to_entity(Architecture, row) if row is not None else None

    async def find(
        self, project_id: UUID, flt: ArchitectureFilter, *, after: CursorKey | None, limit: int
    ) -> list[Architecture]:
        stmt = sa.select(ArchitectureRow).where(ArchitectureRow.project_id == project_id)
        if not flt.include_archived:
            stmt = stmt.where(ArchitectureRow.archived_at.is_(None))
        if after is not None:
            stmt = stmt.where(
                sa.tuple_(ArchitectureRow.created_at, ArchitectureRow.id) < sa.tuple_(after[0], after[1])
            )
        stmt = stmt.order_by(ArchitectureRow.created_at.desc(), ArchitectureRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(Architecture, row) for row in rows]

    async def create(self, architecture: Architecture) -> Architecture:
        self._session.add(to_row(architecture, ArchitectureRow))
        await self._session.flush()
        return architecture

    async def update(self, architecture: Architecture) -> Architecture:
        await self._session.execute(
            sa.update(ArchitectureRow)
            .where(ArchitectureRow.id == architecture.id)
            .values(to_values(architecture, ArchitectureRow))
        )
        return architecture
