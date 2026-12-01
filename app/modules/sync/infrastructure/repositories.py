"""SQL implementation of the sync repository.

Registry rows and adapter state are upserts on their unique indexes
(``(component, contract_version)``, ``(project_id, component)``), so concurrent first attempts for a
project never race into duplicates. Attempts are append + one update (finish).
"""

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.modules.sync.domain.entities import AdapterRegistration, AdapterState, SyncAttempt
from app.modules.sync.infrastructure.models import AdapterRegistrationRow, AdapterStateRow, SyncAttemptRow
from app.shared.pagination import CursorKey

AGGREGATE_PROJECT = "project"


class SqlSyncRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # -- registry ---------------------------------------------------------------------------------

    async def upsert_registrations(self, registrations: list[AdapterRegistration]) -> None:
        for registration in registrations:
            values = to_values(registration, AdapterRegistrationRow)
            stmt = insert(AdapterRegistrationRow).values(**values)
            stmt = stmt.on_conflict_do_update(
                index_elements=[AdapterRegistrationRow.component, AdapterRegistrationRow.contract_version],
                set_={
                    "schema_version": stmt.excluded.schema_version,
                    "manifest": stmt.excluded.manifest,
                    "enabled": stmt.excluded.enabled,
                },
            )
            await self._session.execute(stmt)

    # -- state ------------------------------------------------------------------------------------

    async def get_state(self, project_id: UUID, component: str) -> AdapterState | None:
        row = await self._session.scalar(
            sa.select(AdapterStateRow)
            .where(AdapterStateRow.project_id == project_id, AdapterStateRow.component == component)
            .limit(1)
        )
        return to_entity(AdapterState, row) if row is not None else None

    async def list_states(self, org_id: UUID, project_id: UUID) -> list[AdapterState]:
        rows = await self._session.scalars(
            sa.select(AdapterStateRow).where(
                AdapterStateRow.org_id == org_id, AdapterStateRow.project_id == project_id
            )
        )
        return [to_entity(AdapterState, row) for row in rows.all()]

    async def upsert_state(self, state: AdapterState) -> None:
        values = to_values(state, AdapterStateRow)
        stmt = insert(AdapterStateRow).values(**values)
        updatable = {
            key: getattr(stmt.excluded, key)
            for key in values
            if key not in {"id", "org_id", "project_id", "component"}
        }
        stmt = stmt.on_conflict_do_update(
            index_elements=[AdapterStateRow.project_id, AdapterStateRow.component], set_=updatable
        )
        await self._session.execute(stmt)

    # -- attempts ---------------------------------------------------------------------------------

    async def insert_attempt(self, attempt: SyncAttempt) -> None:
        self._session.add(to_row(attempt, SyncAttemptRow))
        await self._session.flush()

    async def update_attempt(self, attempt: SyncAttempt) -> None:
        await self._session.execute(
            sa.update(SyncAttemptRow)
            .where(SyncAttemptRow.id == attempt.id)
            .values(to_values(attempt, SyncAttemptRow))
        )

    async def get_attempt(self, org_id: UUID, attempt_id: UUID) -> SyncAttempt | None:
        row = await self._session.scalar(
            sa.select(SyncAttemptRow)
            .where(SyncAttemptRow.org_id == org_id, SyncAttemptRow.id == attempt_id)
            .limit(1)
        )
        return to_entity(SyncAttempt, row) if row is not None else None

    async def attempt_by_key(self, org_id: UUID, component: str, key: str) -> SyncAttempt | None:
        row = await self._session.scalar(
            sa.select(SyncAttemptRow)
            .where(
                SyncAttemptRow.idempotency_key == key,
                SyncAttemptRow.org_id == org_id,
                SyncAttemptRow.component == component,
            )
            .limit(1)
        )
        return to_entity(SyncAttempt, row) if row is not None else None

    async def latest_attempts(self, org_id: UUID, project_id: UUID) -> dict[str, SyncAttempt]:
        stmt = (
            sa.select(SyncAttemptRow)
            .where(SyncAttemptRow.org_id == org_id, SyncAttemptRow.project_id == project_id)
            .distinct(SyncAttemptRow.component)
            .order_by(SyncAttemptRow.component, SyncAttemptRow.started_at.desc(), SyncAttemptRow.id.desc())
        )
        rows = (await self._session.scalars(stmt)).all()
        return {row.component: to_entity(SyncAttempt, row) for row in rows}

    async def find_attempts(
        self,
        org_id: UUID,
        project_id: UUID,
        *,
        component: str | None,
        after: CursorKey | None,
        limit: int,
    ) -> list[SyncAttempt]:
        row = SyncAttemptRow
        stmt = sa.select(row).where(row.org_id == org_id, row.project_id == project_id)
        if component is not None:
            stmt = stmt.where(row.component == component)
        if after is not None:
            stmt = stmt.where(sa.tuple_(row.started_at, row.id) < sa.tuple_(after[0], after[1]))
        stmt = stmt.order_by(row.started_at.desc(), row.id.desc()).limit(limit)
        return [to_entity(SyncAttempt, item) for item in (await self._session.scalars(stmt)).all()]

    # -- events -----------------------------------------------------------------------------------

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        aggregate_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None:
        await outbox.write(
            self._session,
            OutboxEvent(
                org_id=org_id,
                event_type=event_type,
                aggregate_type=AGGREGATE_PROJECT,
                aggregate_id=aggregate_id,
                architecture_id=architecture_id,
                payload=payload,
            ),
        )


__all__ = ["SqlSyncRepository"]
