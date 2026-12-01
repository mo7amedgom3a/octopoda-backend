"""``WarehousePort`` against a real Postgres: what agents, MCP and ui_schema consume (M-WH-04).

The port is exercised the way another module would use it — no HTTP, no warehouse tables.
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
from app.core.ids import IdPrefix, decode
from app.main import create_app
from app.modules.catalog.application.queries import KindQueries
from app.modules.catalog.infrastructure.repositories import SqlKindRepository
from app.modules.projects.application.services import ProjectsService
from app.modules.projects.infrastructure.repositories import (
    SqlArchitectureRepository,
    SqlProjectRepository,
)
from app.modules.warehouse.adapters.catalog_adapter import CatalogKindLookupAdapter
from app.modules.warehouse.adapters.projects_adapter import ProjectsScopeAdapter
from app.modules.warehouse.application.queries import WarehouseQueries
from app.modules.warehouse.application.services import ChangeSetService
from app.modules.warehouse.application.validation import ChangeSetValidator
from app.modules.warehouse.domain.repositories import GraphRepository
from app.modules.warehouse.infrastructure.repositories import (
    SqlChangeSetRepository,
    SqlConflictRepository,
    SqlGraphRepository,
    SqlProposalRepository,
    SqlProvenanceRepository,
)
from app.modules.warehouse.ports.inbound import ProposalDraft, WarehousePort
from app.shared.authz import ActorContext, Role
from app.shared.vocabulary import ActorRef, ActorType


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM warehouse.components LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="warehouse schema not available")

FIVE_OPS: list[dict[str, Any]] = [
    {
        "op": "component.add",
        "component": {
            "tempId": "vpc",
            "handle": "orders-vpc",
            "kind": "aws_vpc",
            "overrides": {"cidr_block": "10.0.0.0/16"},
        },
    },
    {
        "op": "component.add",
        "component": {
            "tempId": "subnet",
            "handle": "private-a",
            "kind": "aws_subnet",
            "parentId": "vpc",
        },
    },
    {
        "op": "component.add",
        "component": {
            "tempId": "api",
            "handle": "orders-api",
            "kind": "aws_lambda_function",
            "parentId": "subnet",
        },
    },
    {
        "op": "component.add",
        "component": {"tempId": "bucket", "handle": "invoices", "kind": "aws_s3_bucket"},
    },
    {
        "op": "edge.add",
        "edge": {"tempId": "e1", "fromId": "api", "toId": "bucket", "intent": "writes_to"},
    },
]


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
        parameters = {"org_pattern": "wh-port-%", "user_pattern": "dev+whport%@octopoda.local"}
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


# --- setup -----------------------------------------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _tenant(client: TestClient) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:8]
    owner = client.post("/v1/auth/dev-token", json={"email": f"dev+whport{suffix}@octopoda.local"}).json()
    org = client.post(
        "/v1/orgs",
        json={"name": f"Port tenant {suffix}", "slug": f"wh-port-{suffix}"},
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
    applied = client.post(
        f"/v1/architectures/{architecture['id']}/change-sets",
        json={"baseRevision": 0, "source": {"component": "dsl"}, "ops": FIVE_OPS},
        headers={**_auth(owner["accessToken"]), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert applied.status_code == 200, applied.text
    return {
        "owner": owner,
        "token": owner["accessToken"],
        "org": org,
        "project": project,
        "architecture": architecture,
        "id_map": applied.json()["idMap"],
    }


def _port(session: AsyncSession) -> WarehousePort:
    graph: GraphRepository = SqlGraphRepository(session)
    validator = ChangeSetValidator(
        graph, CatalogKindLookupAdapter(KindQueries(SqlKindRepository(session), None))
    )
    service = ChangeSetService(
        session,
        graph=graph,
        change_sets=SqlChangeSetRepository(session),
        provenance=SqlProvenanceRepository(session),
        proposals=SqlProposalRepository(session),
        conflicts=SqlConflictRepository(session),
        validator=validator,
    )
    projects = ProjectsService(
        session,
        projects=SqlProjectRepository(session),
        architectures=SqlArchitectureRepository(session),
    )
    return WarehouseQueries(
        graph,
        validator,
        service,
        ProjectsScopeAdapter(projects),
        SqlProposalRepository(session),
        SqlChangeSetRepository(session),
    )


def _actor(tenant: dict[str, Any]) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.AGENT, id="tok_01M8KR8G5SE62RMRX0X5ZCNAD1"),
        org_id=decode(tenant["org"]["id"], IdPrefix.ORGANIZATION),
        org_slug=tenant["org"]["slug"],
        role=Role.ENGINEER,
        scopes=frozenset({"arch:read", "arch:propose"}),
    )


def _run(tenant: dict[str, Any], body: Any) -> Any:
    """One engine per call: the app's engine is bound to the TestClient event loop."""
    org = decode(tenant["org"]["id"], IdPrefix.ORGANIZATION)
    project = decode(tenant["project"]["id"], IdPrefix.PROJECT)
    arch = decode(tenant["architecture"]["id"], IdPrefix.ARCHITECTURE)

    async def run() -> Any:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                result = await body(_port(session), org, project, arch)
                await session.commit()
                return result
        finally:
            await engine.dispose()

    return asyncio.run(run())


# --- tests -----------------------------------------------------------------------------------


def test_graph_read_matches_the_http_view(client: TestClient) -> None:
    tenant = _tenant(client)
    http = client.get(
        f"/v1/architectures/{tenant['architecture']['id']}/graph", headers=_auth(tenant["token"])
    ).json()

    graph = _run(tenant, lambda port, org, project, arch: port.get_graph(org, arch))

    assert graph is not None
    assert graph.revision == http["revision"] == 1
    assert set(graph.components) == {decode(item["id"], IdPrefix.COMPONENT) for item in http["components"]}
    by_handle = {component.handle: component for component in graph.components.values()}
    assert by_handle["orders-api"].kind == "aws_lambda_function"
    assert by_handle["orders-api"].canonical_kind == "serverless_function"
    assert by_handle["private-a"].parent_id == by_handle["orders-vpc"].id
    assert len(graph.connections) == 1


def test_blast_radius_of_a_vpc_covers_everything_inside_it(client: TestClient) -> None:
    tenant = _tenant(client)
    vpc = decode(tenant["id_map"]["vpc"], IdPrefix.COMPONENT)
    bucket = decode(tenant["id_map"]["bucket"], IdPrefix.COMPONENT)
    api = decode(tenant["id_map"]["api"], IdPrefix.COMPONENT)
    subnet = decode(tenant["id_map"]["subnet"], IdPrefix.COMPONENT)

    radius = _run(tenant, lambda port, org, project, arch: port.blast_radius(org, arch, [vpc]))

    assert radius == {vpc, subnet, api}
    behind_bucket = _run(tenant, lambda port, org, project, arch: port.blast_radius(org, arch, [bucket]))
    assert behind_bucket == {bucket, api}


def test_query_components_filters_by_kind(client: TestClient) -> None:
    tenant = _tenant(client)

    subnets = _run(
        tenant,
        lambda port, org, project, arch: port.query_components(org, arch, kind="aws_subnet"),
    )
    matching = _run(
        tenant,
        lambda port, org, project, arch: port.query_components(org, arch, handle_prefix="orders-"),
    )

    assert [component.handle for component in subnets] == ["private-a"]
    assert {component.handle for component in matching} == {"orders-vpc", "orders-api"}


def test_port_validate_is_the_same_pipeline(client: TestClient) -> None:
    tenant = _tenant(client)

    result = _run(
        tenant,
        lambda port, org, project, arch: port.validate(
            org,
            arch,
            [
                {
                    "op": "component.add",
                    "component": {"handle": "nested", "kind": "aws_s3_bucket", "parentId": "missing"},
                }
            ],
        ),
    )

    assert result.ok is False
    assert result.current_revision == 1
    assert any("missing" in issue["message"] for issue in result.issues)


def test_port_propose_creates_a_proposal_without_applying(client: TestClient) -> None:
    tenant = _tenant(client)

    ref = _run(
        tenant,
        lambda port, org, project, arch: port.propose(
            _actor(tenant),
            org,
            arch,
            ProposalDraft(
                base_revision=1,
                title="Move the API to a private subnet",
                ops=[
                    {
                        "op": "component.add",
                        "component": {
                            "handle": "private-b",
                            "kind": "aws_subnet",
                            "parentId": decode(tenant["id_map"]["vpc"], IdPrefix.COMPONENT),
                        },
                    }
                ],
                source="agent",
            ),
        ),
    )

    assert ref is not None
    assert ref.status == "open"
    graph = client.get(
        f"/v1/architectures/{tenant['architecture']['id']}/graph", headers=_auth(tenant["token"])
    ).json()
    assert graph["revision"] == 1
    assert "private-b" not in {component["handle"] for component in graph["components"]}
