"""Postgres repositories for workspaces and terminal tickets."""

from collections.abc import Collection
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.execution.domain.entities import TerminalTicket, Workspace
from app.modules.execution.domain.value_objects import ACTIVE_STATUSES, ImageKey, WorkspaceStatus
from app.modules.execution.infrastructure import models as m


class SqlWorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, workspace: Workspace) -> Workspace | None:
        try:
            async with self._session.begin_nested():
                self._session.add(to_row(workspace, m.WorkspaceRow))
                await self._session.flush()
        except IntegrityError:
            return None
        return workspace

    async def get(self, workspace_id: UUID) -> Workspace | None:
        row = await self._session.scalar(sa.select(m.WorkspaceRow).where(m.WorkspaceRow.id == workspace_id))
        return to_entity(Workspace, row) if row is not None else None

    async def get_for_update(self, workspace_id: UUID) -> Workspace | None:
        row = await self._session.scalar(
            sa.select(m.WorkspaceRow).where(m.WorkspaceRow.id == workspace_id).with_for_update()
        )
        return to_entity(Workspace, row) if row is not None else None

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> Workspace | None:
        row = await self._session.scalar(
            sa.select(m.WorkspaceRow).where(
                m.WorkspaceRow.org_id == org_id, m.WorkspaceRow.idempotency_key == idempotency_key
            )
        )
        return to_entity(Workspace, row) if row is not None else None

    async def update(self, workspace: Workspace) -> Workspace:
        values = to_values(workspace, m.WorkspaceRow)
        values.pop("id", None)
        await self._session.execute(
            sa.update(m.WorkspaceRow).where(m.WorkspaceRow.id == workspace.id).values(values)
        )
        await self._session.flush()
        return workspace

    async def list_for_project(
        self,
        org_id: UUID,
        project_id: UUID,
        *,
        include_deleted: bool,
        limit: int,
        exclude_images: Collection[ImageKey] | None = None,
    ) -> list[Workspace]:
        query = sa.select(m.WorkspaceRow).where(
            m.WorkspaceRow.org_id == org_id, m.WorkspaceRow.project_id == project_id
        )
        if not include_deleted:
            query = query.where(m.WorkspaceRow.status != WorkspaceStatus.DELETED)
        if exclude_images is not None:
            query = query.where(m.WorkspaceRow.image_key.not_in([image.value for image in exclude_images]))
        rows = await self._session.scalars(query.order_by(m.WorkspaceRow.created_at.desc()).limit(limit))
        return [to_entity(Workspace, row) for row in rows]

    async def latest_for_architecture(
        self, org_id: UUID, architecture_id: UUID, *, statuses: Collection[WorkspaceStatus]
    ) -> list[Workspace]:
        """The architecture's workspaces in these statuses, newest first (a handful at most)."""
        rows = await self._session.scalars(
            sa.select(m.WorkspaceRow)
            .where(
                m.WorkspaceRow.org_id == org_id,
                m.WorkspaceRow.architecture_id == architecture_id,
                m.WorkspaceRow.status.in_(list(statuses)),
            )
            .order_by(m.WorkspaceRow.created_at.desc())
            .limit(20)
        )
        return [to_entity(Workspace, row) for row in rows]

    async def count_active(
        self,
        org_id: UUID,
        *,
        images: Collection[ImageKey] | None = None,
        exclude_images: Collection[ImageKey] | None = None,
    ) -> int:
        query = (
            sa.select(sa.func.count())
            .select_from(m.WorkspaceRow)
            .where(m.WorkspaceRow.org_id == org_id, m.WorkspaceRow.status.in_(list(ACTIVE_STATUSES)))
        )
        if images is not None:
            query = query.where(m.WorkspaceRow.image_key.in_([image.value for image in images]))
        if exclude_images is not None:
            query = query.where(m.WorkspaceRow.image_key.not_in([image.value for image in exclude_images]))
        count = await self._session.scalar(query)
        return int(count or 0)


class SqlTerminalTicketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, ticket: TerminalTicket) -> TerminalTicket:
        self._session.add(to_row(ticket, m.TerminalTicketRow))
        await self._session.flush()
        return ticket
