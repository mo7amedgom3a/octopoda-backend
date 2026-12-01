"""SQL implementation of the git store (repositories + ci_syncs)."""

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.modules.git_integration.domain.entities import CiSync, Repository
from app.modules.git_integration.infrastructure.models import CiSyncRow, RepositoryRow
from app.shared.pagination import CursorKey


class SqlGitStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def binding_for_architecture(self, org_id: UUID, architecture_id: UUID) -> Repository | None:
        row = await self._session.scalar(
            sa.select(RepositoryRow)
            .where(
                RepositoryRow.org_id == org_id,
                RepositoryRow.architecture_id == architecture_id,
                RepositoryRow.disconnected_at.is_(None),
            )
            .order_by(RepositoryRow.created_at.desc())
            .limit(1)
        )
        return to_entity(Repository, row) if row is not None else None

    async def get_repository(self, org_id: UUID, repository_id: UUID) -> Repository | None:
        row = await self._session.scalar(
            sa.select(RepositoryRow).where(RepositoryRow.org_id == org_id, RepositoryRow.id == repository_id)
        )
        return to_entity(Repository, row) if row is not None else None

    async def find_repository(
        self, project_id: UUID, provider: str, full_name: str, root_path: str
    ) -> Repository | None:
        row = await self._session.scalar(
            sa.select(RepositoryRow).where(
                RepositoryRow.project_id == project_id,
                RepositoryRow.provider == provider,
                RepositoryRow.full_name == full_name,
                RepositoryRow.root_path == root_path,
            )
        )
        return to_entity(Repository, row) if row is not None else None

    async def insert_repository(self, repository: Repository) -> None:
        self._session.add(to_row(repository, RepositoryRow))
        await self._session.flush()

    async def update_repository(self, repository: Repository) -> None:
        await self._session.execute(
            sa.update(RepositoryRow)
            .where(RepositoryRow.id == repository.id)
            .values(to_values(repository, RepositoryRow))
        )

    async def insert_sync(self, sync: CiSync) -> None:
        self._session.add(to_row(sync, CiSyncRow))
        await self._session.flush()

    async def update_sync(self, sync: CiSync) -> None:
        await self._session.execute(
            sa.update(CiSyncRow).where(CiSyncRow.id == sync.id).values(to_values(sync, CiSyncRow))
        )

    async def get_sync(self, sync_id: UUID) -> CiSync | None:
        row = await self._session.scalar(sa.select(CiSyncRow).where(CiSyncRow.id == sync_id))
        return to_entity(CiSync, row) if row is not None else None

    async def list_syncs(
        self, org_id: UUID, repository_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[CiSync]:
        stmt = sa.select(CiSyncRow).where(
            CiSyncRow.org_id == org_id, CiSyncRow.repository_id == repository_id
        )
        if after is not None:
            stmt = stmt.where(sa.tuple_(CiSyncRow.created_at, CiSyncRow.id) < sa.tuple_(after[0], after[1]))
        stmt = stmt.order_by(CiSyncRow.created_at.desc(), CiSyncRow.id.desc()).limit(limit)
        return [to_entity(CiSync, row) for row in (await self._session.scalars(stmt)).all()]

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        sync_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None:
        await outbox.write(
            self._session,
            OutboxEvent(
                org_id=org_id,
                event_type=event_type,
                aggregate_type="git_sync",
                aggregate_id=sync_id,
                architecture_id=architecture_id,
                payload=payload,
            ),
        )


__all__ = ["SqlGitStore"]
