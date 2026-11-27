"""Data layer against a real Postgres (skipped when the database is not reachable).

Walks the main write path — org → project → architecture → graph head → component with
provenance → change set → version — through Pydantic entities and ORM rows, and checks that the
unique indexes protect idempotency. Everything runs in one transaction that is rolled back.
"""

from collections.abc import AsyncIterator
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings
from app.core.db.mapping import to_entity, to_row
from app.modules.identity.domain.entities import Organization
from app.modules.identity.infrastructure.models import OrganizationRow
from app.modules.projects.domain.entities import Architecture, Project
from app.modules.projects.infrastructure.models import ArchitectureRow, ProjectRow
from app.modules.versions.domain.entities import Version
from app.modules.versions.domain.value_objects import VersionManifest
from app.modules.versions.infrastructure.models import VersionRow
from app.modules.warehouse.domain.change_set.ops import ComponentUpdate
from app.modules.warehouse.domain.entities import ChangeSet, Component, GraphHead, ProvenanceRecord
from app.modules.warehouse.domain.value_objects import ChangeOrigin, ChangeSource, GraphSubject
from app.modules.warehouse.infrastructure.models import (
    ChangeSetRow,
    ComponentRow,
    GraphHeadRow,
    ProvenanceRow,
)
from app.shared.ids import new_id
from app.shared.vocabulary import ActorRef, ActorType, Authority

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1 FROM warehouse.components LIMIT 0"))
    except Exception as exc:  # noqa: BLE001
        await engine.dispose()
        pytest.skip(f"database with migrated schema not available: {exc.__class__.__name__}")
    async with engine.connect() as conn:
        trans = await conn.begin()
        async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as s:
            yield s
        await trans.rollback()
    await engine.dispose()


async def test_write_path_round_trips_through_entities(session: AsyncSession) -> None:
    actor = ActorRef(type=ActorType.USER, id="usr_test", name="Test")

    org = Organization(slug=f"acme-{new_id().hex[:8]}", name="Acme", home_region="me-central-1")
    project = Project(org_id=org.id, slug="orders-platform", name="Orders platform")
    arch = Architecture(
        org_id=org.id, project_id=project.id, slug="orders-api", name="orders-api", region="me-central-1"
    )
    head = GraphHead(architecture_id=arch.id, org_id=org.id, revision=1)
    db = Component(
        org_id=org.id,
        architecture_id=arch.id,
        handle="orders-db",
        name="orders-db",
        canonical_kind_id="relational_db",
        resource_type_key="aws_db_instance",
        overrides={"engine": "postgres", "multi_az": True},
        source_refs=[
            {"type": "terraform", "address": "aws_db_instance.orders_db", "file": "rds.tf", "line": 42}
        ],
        created_revision=1,
        updated_revision=1,
    )
    change_set = ChangeSet(
        org_id=org.id,
        project_id=project.id,
        architecture_id=arch.id,
        base_revision=0,
        applied_revision=1,
        origin=ChangeOrigin.DSL,
        actor_type=actor.type,
        actor_id=actor.id,
        actor=actor,
        source=ChangeSource(component="dsl", ref="orders.octo:14"),
        idempotency_key="dsl-orders-api-0-7f2c",
        ops=[ComponentUpdate(target_id=db.id, path="/config/overrides/multi_az", value=True)],
    )
    provenance = ProvenanceRecord(
        org_id=org.id,
        architecture_id=arch.id,
        subject_type=GraphSubject.COMPONENT,
        subject_id=db.id,
        path="/config/overrides/multi_az",
        authority=Authority.USER,
        source="dsl",
        ref="orders.octo:14",
        change_set_id=change_set.id,
        revision=1,
        actor=actor,
    )
    version = Version(
        org_id=org.id,
        project_id=project.id,
        architecture_id=arch.id,
        seq=1,
        label="v1.1",
        change_set_id=change_set.id,
        graph_revision=1,
        message="initial import",
        manifest=VersionManifest(components={db.id: new_id()}),
        graph_hash="0" * 64,
        schema_version="1.0.0",
        created_by=actor,
    )

    pairs = [
        (org, OrganizationRow),
        (project, ProjectRow),
        (arch, ArchitectureRow),
        (head, GraphHeadRow),
        (db, ComponentRow),
        (change_set, ChangeSetRow),
        (provenance, ProvenanceRow),
        (version, VersionRow),
    ]
    session.add_all([to_row(entity, row_cls) for entity, row_cls in pairs])
    await session.flush()
    session.expunge_all()

    for entity, row_cls in pairs:
        key = (entity.architecture_id,) if row_cls is GraphHeadRow else (entity.id,)  # type: ignore[attr-defined]
        loaded = await session.get(row_cls, key[0])
        assert loaded is not None, row_cls.__name__
        assert to_entity(type(entity), loaded) == entity, row_cls.__name__

    # The stored change set keeps typed ops and camelCase JSONB keys.
    raw_ops = (
        await session.execute(sa.select(ChangeSetRow.ops).where(ChangeSetRow.id == change_set.id))
    ).scalar_one()
    assert raw_ops[0]["op"] == "component.update"
    assert UUID(raw_ops[0]["targetId"]) == db.id


async def test_unique_indexes_enforce_idempotency_and_handles(session: AsyncSession) -> None:
    actor = ActorRef(type=ActorType.CI, id="tok_ci")
    org_id, project_id, arch_id = new_id(), new_id(), new_id()

    def change_set() -> ChangeSet:
        return ChangeSet(
            org_id=org_id,
            project_id=project_id,
            architecture_id=arch_id,
            base_revision=3,
            origin=ChangeOrigin.IMPORT,
            actor_type=actor.type,
            actor_id=actor.id,
            actor=actor,
            source=ChangeSource(component="terraform-import"),
            idempotency_key="import-9f2c1ab",
            ops=[],
        )

    session.add(to_row(change_set(), ChangeSetRow))
    await session.flush()
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            session.add(to_row(change_set(), ChangeSetRow))
            await session.flush()

    def component(handle: str) -> Component:
        return Component(
            org_id=org_id,
            architecture_id=arch_id,
            handle=handle,
            name=handle,
            resource_type_key="aws_s3_bucket",
            created_revision=1,
            updated_revision=1,
        )

    session.add(to_row(component("invoices"), ComponentRow))
    await session.flush()
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            session.add(to_row(component("invoices"), ComponentRow))
            await session.flush()
