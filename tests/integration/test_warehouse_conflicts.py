"""Authority conflicts against a real Postgres: a person's field vs a Terraform import.

The public route cannot claim ``source.component="terraform-import"`` (WH5), so the import side of
these tests calls the service directly — which is exactly how the P4 importer will submit.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings
from app.core.ids import IdPrefix, decode, encode
from app.main import create_app
from app.modules.catalog.application.queries import KindQueries
from app.modules.catalog.infrastructure.repositories import SqlKindRepository
from app.modules.warehouse.adapters.catalog_adapter import CatalogKindLookupAdapter
from app.modules.warehouse.application.dto import ApplyResult, ChangeScope
from app.modules.warehouse.application.services import ChangeSetService
from app.modules.warehouse.application.validation import ChangeSetValidator
from app.modules.warehouse.domain.change_set.envelope import ChangeSetRequest
from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.value_objects import ChangeOrigin, ChangeSource
from app.modules.warehouse.infrastructure.repositories import (
    SqlChangeSetRepository,
    SqlConflictRepository,
    SqlGraphRepository,
    SqlProposalRepository,
    SqlProvenanceRepository,
)
from app.shared.authz import ActorContext, Role
from app.shared.vocabulary import ActorRef, ActorType


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM warehouse.provenance LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="warehouse schema not available")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        statements = (
            f"DELETE FROM warehouse.conflicts WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.proposals WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.provenance WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.revisions WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.change_sets WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.connection_revisions WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.component_revisions WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.connections WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.components WHERE org_id IN ({orgs})",
            f"DELETE FROM warehouse.graph_heads WHERE org_id IN ({orgs})",
            f"DELETE FROM core.outbox_events WHERE org_id IN ({orgs})",
            f"DELETE FROM audit.events WHERE org_id IN ({orgs})",
            f"DELETE FROM sync.sync_attempts WHERE org_id IN ({orgs})",
            f"DELETE FROM sync.adapter_states WHERE org_id IN ({orgs})",
            f"DELETE FROM projects.architectures WHERE org_id IN ({orgs})",
            f"DELETE FROM projects.projects WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.api_tokens WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.api_tokens WHERE created_by IN ({users})",
            f"DELETE FROM identity.memberships WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.memberships WHERE user_id IN ({users})",
            f"DELETE FROM identity.organizations WHERE id IN ({orgs})",
            f"DELETE FROM identity.users WHERE id IN ({users})",
        )
        parameters = {"org_pattern": "wh-cf-%", "user_pattern": "dev+whcf%@octopoda.local"}
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


# --- helpers ---------------------------------------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _sign_in(client: TestClient) -> dict[str, Any]:
    email = f"dev+whcf{uuid.uuid4().hex[:8]}@octopoda.local"
    res = client.post("/v1/auth/dev-token", json={"email": email})
    assert res.status_code == 200, res.text
    return res.json()


def _owner_context(owner: dict[str, Any], org: dict[str, Any], project: dict[str, Any]) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id=owner["actor"]["id"], name=owner["actor"].get("name")),
        org_id=decode(org["id"], IdPrefix.ORGANIZATION),
        org_slug=org["slug"],
        role=Role.OWNER,
        scopes=frozenset(),
    )


def _scope(org: dict[str, Any], project: dict[str, Any], architecture: dict[str, Any]) -> ChangeScope:
    return ChangeScope(
        org_id=decode(org["id"], IdPrefix.ORGANIZATION),
        project_id=decode(project["id"], IdPrefix.PROJECT),
        architecture_id=decode(architecture["id"], IdPrefix.ARCHITECTURE),
    )


def _service(session: AsyncSession) -> ChangeSetService:
    graph = SqlGraphRepository(session)
    return ChangeSetService(
        session,
        graph=graph,
        change_sets=SqlChangeSetRepository(session),
        provenance=SqlProvenanceRepository(session),
        proposals=SqlProposalRepository(session),
        conflicts=SqlConflictRepository(session),
        validator=ChangeSetValidator(
            graph, CatalogKindLookupAdapter(KindQueries(SqlKindRepository(session), None))
        ),
    )


async def _submit_import(
    actor: ActorContext, scope: ChangeScope, ops: list[ChangeOp], *, key: str
) -> ApplyResult:
    """Own engine per call: the app's engine is bound to the TestClient's event loop."""
    engine = create_async_engine(get_settings().database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            result = await _service(session).submit(
                actor,
                scope,
                ChangeSetRequest(
                    base_revision=1,
                    source=ChangeSource(component="terraform-import", ref="aws_db_instance.orders"),
                    ops=ops,
                    origin=ChangeOrigin.IMPORT,
                ),
                idempotency_key=key,
            )
            await session.commit()
            return result
    finally:
        await engine.dispose()


def _import_update(component_id: str, value: Any) -> list[ChangeOp]:
    """An importer submits through the port, which decodes ``cmp_…`` ids; here we decode directly."""
    return [
        {
            "op": "component.update",
            "targetId": decode(component_id, IdPrefix.COMPONENT),
            "path": "/overrides/multi_az",
            "value": value,
        }
    ]


def _tenant(client: TestClient) -> dict[str, Any]:
    owner = _sign_in(client)
    suffix = uuid.uuid4().hex[:8]
    org = client.post(
        "/v1/orgs",
        json={"name": f"Warehouse conflicts {suffix}", "slug": f"wh-cf-{suffix}"},
        headers=_auth(owner["accessToken"]),
    ).json()["organization"]
    project = client.post(
        f"/v1/orgs/{org['slug']}/projects",
        json={"name": "Orders"},
        headers=_auth(owner["accessToken"]),
    ).json()
    architecture = client.post(
        f"/v1/projects/{project['id']}/architectures",
        json={"name": "orders-api"},
        headers=_auth(owner["accessToken"]),
    ).json()
    return {
        "owner": owner,
        "token": owner["accessToken"],
        "org": org,
        "project": project,
        "architecture": architecture,
        "arc": architecture["id"],
    }


def _seed_user_field(client: TestClient, tenant: dict[str, Any]) -> str:
    """A person sets ``multi_az`` on a database: the path becomes ``user`` authority."""
    res = client.post(
        f"/v1/architectures/{tenant['arc']}/change-sets",
        json={
            "baseRevision": 0,
            "source": {"component": "canvas"},
            "ops": [
                {
                    "op": "component.add",
                    "component": {
                        "tempId": "db",
                        "handle": "orders-db",
                        "kind": "aws_db_instance",
                        "overrides": {"multi_az": True},
                    },
                }
            ],
        },
        headers={**_auth(tenant["token"]), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert res.status_code == 200, res.text
    return res.json()["idMap"]["db"]


def _conflict(client: TestClient, tenant: dict[str, Any]) -> dict[str, Any]:
    component_id = _seed_user_field(client, tenant)
    actor = _owner_context(tenant["owner"], tenant["org"], tenant["project"])
    result = asyncio.run(
        _submit_import(
            actor,
            _scope(tenant["org"], tenant["project"], tenant["architecture"]),
            _import_update(component_id, False),
            key=uuid.uuid4().hex,
        )
    )
    assert result.status.value == "conflicted", result.issues
    import_id = encode(IdPrefix.CHANGE_SET, result.change_set.id)
    return {"component_id": component_id, "change_set_id": import_id, "result": result}


def _overrides(client: TestClient, tenant: dict[str, Any], component_id: str) -> dict[str, Any]:
    res = client.get(
        f"/v1/architectures/{tenant['arc']}/components/{component_id}",
        headers=_auth(tenant["token"]),
    )
    assert res.status_code == 200, res.text
    return res.json()["overrides"]


# --- tests -----------------------------------------------------------------------------------


def test_import_over_a_user_field_conflicts_instead_of_overwriting(client: TestClient) -> None:
    tenant = _tenant(client)
    conflict = _conflict(client, tenant)

    assert _overrides(client, tenant, conflict["component_id"]) == {"multi_az": True}

    stored = client.get(f"/v1/change-sets/{conflict['change_set_id']}", headers=_auth(tenant["token"]))
    assert stored.status_code == 200
    body = stored.json()
    assert body["status"] == "conflicted"
    assert body["conflictPaths"] == ["/overrides/multi_az"]

    conflicts = conflict["result"].conflicts
    assert len(conflicts) == 1
    assert conflicts[0].ours.value is True
    assert conflicts[0].theirs.value is False
    assert conflicts[0].ours.authority.value == "user"
    assert conflicts[0].theirs.authority.value == "terraform"


def test_resolve_mine_keeps_the_user_value(client: TestClient) -> None:
    tenant = _tenant(client)
    conflict = _conflict(client, tenant)

    res = client.post(
        f"/v1/change-sets/{conflict['change_set_id']}/resolve",
        json={"resolution": "mine", "reason": "multi-AZ is a deliberate choice"},
        headers=_auth(tenant["token"]),
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["resolution"] == "mine"
    assert body["conflicts"][0]["status"] == "resolved"
    assert body["changeSetId"] is None
    assert _overrides(client, tenant, conflict["component_id"]) == {"multi_az": True}

    stored = client.get(f"/v1/change-sets/{conflict['change_set_id']}", headers=_auth(tenant["token"]))
    assert stored.json()["status"] == "superseded"


def test_resolve_theirs_applies_as_a_fix_change_set(client: TestClient) -> None:
    tenant = _tenant(client)
    conflict = _conflict(client, tenant)

    res = client.post(
        f"/v1/change-sets/{conflict['change_set_id']}/resolve",
        json={"resolution": "theirs"},
        headers=_auth(tenant["token"]),
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["resolution"] == "theirs"
    assert body["conflicts"][0]["status"] == "resolved"
    assert body["changeSetId"] is not None
    assert body["revision"] == 2
    assert _overrides(client, tenant, conflict["component_id"]) == {"multi_az": False}

    fix = client.get(f"/v1/change-sets/{body['changeSetId']}", headers=_auth(tenant["token"]))
    assert fix.json()["origin"] == "fix"
    assert fix.json()["status"] == "applied"


def test_merge_is_refused_with_a_reason(client: TestClient) -> None:
    tenant = _tenant(client)
    conflict = _conflict(client, tenant)

    res = client.post(
        f"/v1/change-sets/{conflict['change_set_id']}/resolve",
        json={"resolution": "merge"},
        headers=_auth(tenant["token"]),
    )

    assert res.status_code == 400
    assert "three-way" in res.json()["error"]["message"]
