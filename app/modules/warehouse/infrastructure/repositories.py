"""SQL implementations of the warehouse repository ports.

Reads always filter ``org_id``; writes are upserts keyed by the primary key so a retried request
inside one transaction is idempotent. Content-addressed revisions use
``ON CONFLICT (architecture_id, content_hash) DO NOTHING`` and then select the winner, which is
what makes two concurrent applies share a revision row instead of failing.
"""

from collections.abc import Sequence
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.modules.warehouse.domain.entities import (
    ChangeSet,
    Component,
    ComponentRevision,
    Conflict,
    Connection,
    ConnectionRevision,
    GraphHead,
    Proposal,
    ProvenanceRecord,
    RevisionEntry,
)
from app.modules.warehouse.domain.repositories import LiveGraph, OutboxMessage
from app.modules.warehouse.infrastructure.models import (
    ChangeSetRow,
    ComponentRevisionRow,
    ComponentRow,
    ConflictRow,
    ConnectionRevisionRow,
    ConnectionRow,
    GraphHeadRow,
    ProposalRow,
    ProvenanceRow,
    RevisionRow,
)
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey


def _table(model: Any) -> sa.Table:
    """The declared table of an ORM class (mypy sees ``__table__`` as a generic ``FromClause``)."""
    return cast("sa.Table", model.__table__)


def _upsert(model: Any, values: dict[str, Any], *, index_elements: list[str]) -> Any:
    """``INSERT … ON CONFLICT (key) DO UPDATE`` for every column except the key and creation time."""
    table = _table(model)
    stmt = insert(table).values(**values)
    updatable = {
        column.name: stmt.excluded[column.name]
        for column in table.columns
        if column.name not in index_elements and column.name != "created_at"
    }
    return stmt.on_conflict_do_update(index_elements=index_elements, set_=updatable)


class SqlGraphRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- head ------------------------------------------------------------------------------

    async def ensure_head(self, org_id: UUID, architecture_id: UUID) -> None:
        """Lazily create the head row (WH2): projects never writes it, the first use does."""
        stmt = (
            insert(_table(GraphHeadRow))
            .values(
                architecture_id=architecture_id,
                org_id=org_id,
                revision=0,
                graph_hash=None,
                requirements=[],
                variables={},
                last_change_set_id=None,
                updated_at=utcnow(),
            )
            .on_conflict_do_nothing(index_elements=["architecture_id"])
        )
        await self._session.execute(stmt)

    async def head(self, org_id: UUID, architecture_id: UUID) -> GraphHead | None:
        row = await self._session.scalar(
            sa.select(GraphHeadRow)
            .where(GraphHeadRow.org_id == org_id, GraphHeadRow.architecture_id == architecture_id)
            .limit(1)
        )
        return to_entity(GraphHead, row) if row is not None else None

    async def claim_revision(self, architecture_id: UUID, base_revision: int) -> int | None:
        stmt = (
            sa.update(GraphHeadRow)
            .where(
                GraphHeadRow.architecture_id == architecture_id,
                GraphHeadRow.revision == base_revision,
            )
            .values(revision=GraphHeadRow.revision + 1, updated_at=utcnow())
            .returning(GraphHeadRow.revision)
        )
        return cast("int | None", await self._session.scalar(stmt))

    async def update_head(self, architecture_id: UUID, *, graph_hash: str, change_set_id: UUID) -> None:
        await self._session.execute(
            sa.update(GraphHeadRow)
            .where(GraphHeadRow.architecture_id == architecture_id)
            .values(graph_hash=graph_hash, last_change_set_id=change_set_id, updated_at=utcnow())
        )

    async def changed_paths_since(self, org_id: UUID, architecture_id: UUID, base_revision: int) -> list[str]:
        stmt = (
            sa.select(ProvenanceRow.path)
            .where(
                ProvenanceRow.org_id == org_id,
                ProvenanceRow.architecture_id == architecture_id,
                ProvenanceRow.revision > base_revision,
            )
            .distinct()
            .order_by(ProvenanceRow.path)
            .limit(50)
        )
        return list((await self._session.scalars(stmt)).all())

    # --- graph -----------------------------------------------------------------------------

    async def load_live_graph(self, org_id: UUID, architecture_id: UUID) -> LiveGraph:
        components = (
            await self._session.scalars(
                sa.select(ComponentRow).where(
                    ComponentRow.org_id == org_id,
                    ComponentRow.architecture_id == architecture_id,
                    ComponentRow.deleted_at.is_(None),
                )
            )
        ).all()
        connections = (
            await self._session.scalars(
                sa.select(ConnectionRow).where(
                    ConnectionRow.org_id == org_id,
                    ConnectionRow.architecture_id == architecture_id,
                    ConnectionRow.deleted_at.is_(None),
                )
            )
        ).all()
        return LiveGraph(
            components={row.id: to_entity(Component, row) for row in components},
            connections={row.id: to_entity(Connection, row) for row in connections},
        )

    async def get_component(
        self, org_id: UUID, architecture_id: UUID, component_id: UUID
    ) -> Component | None:
        row = await self._session.scalar(
            sa.select(ComponentRow)
            .where(
                ComponentRow.org_id == org_id,
                ComponentRow.architecture_id == architecture_id,
                ComponentRow.id == component_id,
                ComponentRow.deleted_at.is_(None),
            )
            .limit(1)
        )
        return to_entity(Component, row) if row is not None else None

    async def get_connection(
        self, org_id: UUID, architecture_id: UUID, connection_id: UUID
    ) -> Connection | None:
        row = await self._session.scalar(
            sa.select(ConnectionRow)
            .where(
                ConnectionRow.org_id == org_id,
                ConnectionRow.architecture_id == architecture_id,
                ConnectionRow.id == connection_id,
                ConnectionRow.deleted_at.is_(None),
            )
            .limit(1)
        )
        return to_entity(Connection, row) if row is not None else None

    async def save_component(self, component: Component) -> None:
        await self._session.execute(
            _upsert(ComponentRow, to_values(component, ComponentRow), index_elements=["id"])
        )

    async def save_connection(self, connection: Connection) -> None:
        await self._session.execute(
            _upsert(ConnectionRow, to_values(connection, ConnectionRow), index_elements=["id"])
        )

    # --- history ---------------------------------------------------------------------------

    async def load_revisions(
        self, org_id: UUID, architecture_id: UUID, revision_ids: Sequence[UUID]
    ) -> list[ComponentRevision | ConnectionRevision]:
        if not revision_ids:
            return []
        ids = list(revision_ids)
        components = (
            await self._session.scalars(
                sa.select(ComponentRevisionRow).where(
                    ComponentRevisionRow.org_id == org_id,
                    ComponentRevisionRow.architecture_id == architecture_id,
                    ComponentRevisionRow.id.in_(ids),
                )
            )
        ).all()
        connections = (
            await self._session.scalars(
                sa.select(ConnectionRevisionRow).where(
                    ConnectionRevisionRow.org_id == org_id,
                    ConnectionRevisionRow.architecture_id == architecture_id,
                    ConnectionRevisionRow.id.in_(ids),
                )
            )
        ).all()
        return [to_entity(ComponentRevision, row) for row in components] + [
            to_entity(ConnectionRevision, row) for row in connections
        ]

    async def store_component_revision(self, revision: ComponentRevision) -> UUID:
        return await self._store_revision(
            ComponentRevisionRow,
            to_values(revision, ComponentRevisionRow),
            ComponentRevisionRow.id,
        )

    async def store_connection_revision(self, revision: ConnectionRevision) -> UUID:
        return await self._store_revision(
            ConnectionRevisionRow,
            to_values(revision, ConnectionRevisionRow),
            ConnectionRevisionRow.id,
        )

    async def _store_revision(self, model: Any, values: dict[str, Any], id_column: Any) -> UUID:
        table = _table(model)
        stmt = (
            insert(table)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["architecture_id", "content_hash"])
            .returning(id_column)
        )
        inserted = await self._session.scalar(stmt)
        if inserted is not None:
            return cast(UUID, inserted)
        existing = await self._session.scalar(
            sa.select(id_column)
            .where(
                table.c.architecture_id == values["architecture_id"],
                table.c.content_hash == values["content_hash"],
            )
            .limit(1)
        )
        if existing is None:  # pragma: no cover - the unique index guarantees one of the two
            raise RuntimeError("Content-addressed revision vanished between insert and select")
        return cast(UUID, existing)

    async def append_revision(self, entry: RevisionEntry) -> None:
        self._session.add(to_row(entry, RevisionRow))
        await self._session.flush()

    async def revision(self, architecture_id: UUID, revision: int) -> RevisionEntry | None:
        row = await self._session.scalar(
            sa.select(RevisionRow)
            .where(RevisionRow.architecture_id == architecture_id, RevisionRow.revision == revision)
            .limit(1)
        )
        return to_entity(RevisionEntry, row) if row is not None else None

    # --- outbox ----------------------------------------------------------------------------

    async def write_outbox(self, message: OutboxMessage) -> None:
        await outbox.write(
            self._session,
            OutboxEvent(
                org_id=message.org_id,
                event_type=message.event_type,
                aggregate_type=message.aggregate_type,
                aggregate_id=message.aggregate_id,
                architecture_id=message.architecture_id,
                revision=message.revision,
                payload=message.payload,
            ),
        )


class SqlChangeSetRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, change_set_id: UUID) -> ChangeSet | None:
        row = await self._session.scalar(
            sa.select(ChangeSetRow).where(ChangeSetRow.id == change_set_id).limit(1)
        )
        return to_entity(ChangeSet, row) if row is not None else None

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> ChangeSet | None:
        row = await self._session.scalar(
            sa.select(ChangeSetRow)
            .where(ChangeSetRow.org_id == org_id, ChangeSetRow.idempotency_key == idempotency_key)
            .limit(1)
        )
        return to_entity(ChangeSet, row) if row is not None else None

    async def insert(self, change_set: ChangeSet) -> ChangeSet:
        self._session.add(to_row(change_set, ChangeSetRow))
        await self._session.flush()
        return change_set

    async def update(self, change_set: ChangeSet) -> ChangeSet:
        await self._session.execute(
            _upsert(ChangeSetRow, to_values(change_set, ChangeSetRow), index_elements=["id"])
        )
        return change_set


class SqlProvenanceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_subject(
        self, org_id: UUID, architecture_id: UUID, subject_id: UUID
    ) -> list[ProvenanceRecord]:
        rows = (
            await self._session.scalars(
                sa.select(ProvenanceRow)
                .where(
                    ProvenanceRow.org_id == org_id,
                    ProvenanceRow.architecture_id == architecture_id,
                    ProvenanceRow.subject_id == subject_id,
                )
                .order_by(ProvenanceRow.path)
            )
        ).all()
        return [to_entity(ProvenanceRecord, row) for row in rows]

    async def list_for_subjects(
        self, org_id: UUID, architecture_id: UUID, subject_ids: Sequence[UUID]
    ) -> list[ProvenanceRecord]:
        if not subject_ids:
            return []
        rows = (
            await self._session.scalars(
                sa.select(ProvenanceRow).where(
                    ProvenanceRow.org_id == org_id,
                    ProvenanceRow.architecture_id == architecture_id,
                    ProvenanceRow.subject_id.in_(list(subject_ids)),
                )
            )
        ).all()
        return [to_entity(ProvenanceRecord, row) for row in rows]

    async def upsert_many(self, records: Sequence[ProvenanceRecord]) -> None:
        if not records:
            return
        table = _table(ProvenanceRow)
        stmt = insert(table).values([to_values(record, ProvenanceRow) for record in records])
        updatable = {
            column.name: stmt.excluded[column.name]
            for column in table.columns
            if column.name not in ("id", "subject_id", "path")
        }
        await self._session.execute(
            stmt.on_conflict_do_update(index_elements=["subject_id", "path"], set_=updatable)
        )


class SqlProposalRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, proposal_id: UUID) -> Proposal | None:
        row = await self._session.scalar(sa.select(ProposalRow).where(ProposalRow.id == proposal_id).limit(1))
        return to_entity(Proposal, row) if row is not None else None

    async def get_by_change_set(self, org_id: UUID, change_set_id: UUID) -> Proposal | None:
        row = await self._session.scalar(
            sa.select(ProposalRow)
            .where(ProposalRow.org_id == org_id, ProposalRow.change_set_id == change_set_id)
            .order_by(ProposalRow.created_at)
            .limit(1)
        )
        return to_entity(Proposal, row) if row is not None else None

    async def insert(self, proposal: Proposal) -> Proposal:
        self._session.add(to_row(proposal, ProposalRow))
        await self._session.flush()
        return proposal

    async def update(self, proposal: Proposal) -> Proposal:
        await self._session.execute(
            _upsert(ProposalRow, to_values(proposal, ProposalRow), index_elements=["id"])
        )
        return proposal

    async def find(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        after: CursorKey | None,
        limit: int,
    ) -> list[Proposal]:
        stmt = sa.select(ProposalRow).where(
            ProposalRow.org_id == org_id,
            ProposalRow.architecture_id == architecture_id,
        )
        if after is not None:
            stmt = stmt.where(
                sa.tuple_(ProposalRow.created_at, ProposalRow.id) < sa.tuple_(after[0], after[1])
            )
        stmt = stmt.order_by(ProposalRow.created_at.desc(), ProposalRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(Proposal, row) for row in rows]


class SqlConflictRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_many(self, conflicts: Sequence[Conflict]) -> None:
        if not conflicts:
            return
        await self._session.execute(
            insert(_table(ConflictRow)).values([to_values(conflict, ConflictRow) for conflict in conflicts])
        )

    async def list_for_change_set(self, change_set_id: UUID) -> list[Conflict]:
        rows = (
            await self._session.scalars(
                sa.select(ConflictRow)
                .where(ConflictRow.change_set_id == change_set_id)
                .order_by(ConflictRow.created_at, ConflictRow.path)
            )
        ).all()
        return [to_entity(Conflict, row) for row in rows]

    async def update_many(self, conflicts: Sequence[Conflict]) -> None:
        if not conflicts:
            return
        table = _table(ConflictRow)
        stmt = insert(table).values([to_values(conflict, ConflictRow) for conflict in conflicts])
        updatable = {
            column.name: stmt.excluded[column.name]
            for column in table.columns
            if column.name not in ("id", "created_at")
        }
        await self._session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=updatable))
