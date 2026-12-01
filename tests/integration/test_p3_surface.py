"""P3 read surface against a real Postgres: versions, layout, view models and realtime.

Skipped when the migrated database is unavailable. Every org is slugged ``p3-…`` and purged.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.main import create_app


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM versions.versions LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="P3 schema not available")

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
    with TestClient(create_app()) as c:  # lifespan starts the outbox relay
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
            f"DELETE FROM versions.version_evidence WHERE org_id IN ({orgs})",
            f"DELETE FROM versions.versions WHERE org_id IN ({orgs})",
            f"DELETE FROM layout.layouts WHERE org_id IN ({orgs})",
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
        parameters = {"org_pattern": "p3-%", "user_pattern": "dev+p3%@octopoda.local"}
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


def _tenant(client: TestClient) -> dict[str, Any]:
    email = f"dev+p3{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = _auth(auth["accessToken"])
    slug = f"p3-{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "P3 tenant", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{org['slug']}/projects", headers=headers, json={"name": "Orders"}).json()
    architecture = client.post(
        f"/v1/projects/{project['id']}/architectures", headers=headers, json={"name": "orders-api"}
    ).json()
    return {
        "token": auth["accessToken"],
        "headers": headers,
        "org": org,
        "project": project,
        "architecture": architecture,
        "arc": architecture["id"],
    }


def _apply(
    client: TestClient,
    tenant: dict[str, Any],
    ops: list[dict[str, Any]],
    *,
    base: int = 0,
    source: str = "dsl",
) -> dict[str, Any]:
    res = client.post(
        f"/v1/architectures/{tenant['arc']}/change-sets",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={"baseRevision": base, "source": {"component": source}, "ops": ops},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _versions(client: TestClient, tenant: dict[str, Any]) -> list[dict[str, Any]]:
    res = client.get(f"/v1/architectures/{tenant['arc']}/versions", headers=tenant["headers"])
    assert res.status_code == 200, res.text
    return res.json()["data"]


# --- versions --------------------------------------------------------------------------------


def test_apply_freezes_a_version(client: TestClient) -> None:
    tenant = _tenant(client)
    applied = _apply(client, tenant, FIVE_OPS)

    versions = _versions(client, tenant)

    assert len(versions) == 1
    version = versions[0]
    assert version["seq"] == 1
    assert version["label"] == "v1"
    assert version["status"] == "ready"
    assert version["graphRevision"] == applied["revision"] == 1
    assert version["changeSetId"] == applied["changeSet"]["id"]
    assert version["createdBy"]["type"] == "user"


def test_version_history_is_ordered_and_sequential(client: TestClient) -> None:
    tenant = _tenant(client)
    first = _apply(client, tenant, FIVE_OPS)
    second = _apply(
        client,
        tenant,
        [{"op": "component.add", "component": {"handle": "later", "kind": "aws_vpc"}}],
        base=first["revision"],
    )
    assert second["revision"] == 2

    versions = _versions(client, tenant)
    assert [version["seq"] for version in versions] == [2, 1]


def test_version_graph_is_rebuilt_from_the_manifest(client: TestClient) -> None:
    tenant = _tenant(client)
    _apply(client, tenant, FIVE_OPS)
    version = _versions(client, tenant)[0]

    res = client.get(f"/v1/architectures/{tenant['arc']}/versions/{version['id']}", headers=tenant["headers"])

    assert res.status_code == 200, res.text
    body = res.json()
    assert sorted(doc["document"]["handle"] for doc in body["components"]) == [
        "invoices",
        "orders-api",
        "orders-vpc",
        "private-a",
    ]
    assert body["connections"][0]["document"]["intent"] == "writes_to"


def test_diff_reports_a_rename_as_changed(client: TestClient) -> None:
    tenant = _tenant(client)
    first = _apply(client, tenant, FIVE_OPS)
    vpc = first["idMap"]["vpc"]
    _apply(
        client,
        tenant,
        [{"op": "component.update", "targetId": vpc, "path": "/handle", "value": "renamed-vpc"}],
        base=1,
    )

    res = client.get(
        f"/v1/architectures/{tenant['arc']}/diff",
        headers=tenant["headers"],
        params={"from": 1, "to": 2},
    )

    assert res.status_code == 200, res.text
    components = res.json()["components"]
    assert components["changed"] == [vpc]
    assert components["added"] == []
    assert components["removed"] == []


def test_diff_reports_added_and_removed(client: TestClient) -> None:
    tenant = _tenant(client)
    first = _apply(client, tenant, FIVE_OPS)
    bucket = first["idMap"]["bucket"]
    _apply(client, tenant, [{"op": "component.remove", "targetId": bucket}], base=1)

    res = client.get(
        f"/v1/architectures/{tenant['arc']}/diff",
        headers=tenant["headers"],
        params={"from": 1, "to": 2},
    )

    assert bucket in res.json()["components"]["removed"]


def test_restore_creates_a_proposal_and_leaves_the_head(client: TestClient) -> None:
    tenant = _tenant(client)
    first = _apply(client, tenant, FIVE_OPS)
    vpc = first["idMap"]["vpc"]
    _apply(
        client,
        tenant,
        [{"op": "component.update", "targetId": vpc, "path": "/handle", "value": "renamed-vpc"}],
        base=1,
    )
    old = next(version for version in _versions(client, tenant) if version["seq"] == 1)

    res = client.post(
        f"/v1/architectures/{tenant['arc']}/versions/{old['id']}/restore",
        headers=tenant["headers"],
        json={"title": "Roll back the rename"},
    )

    assert res.status_code == 201, res.text
    assert res.json()["ops"] >= 1
    graph = client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=tenant["headers"]).json()
    assert graph["revision"] == 2
    assert "renamed-vpc" in {component["handle"] for component in graph["components"]}
    proposal = client.get("/v1/proposals/" + res.json()["proposalId"], headers=tenant["headers"]).json()
    assert proposal["status"] == "open"


# --- layout ----------------------------------------------------------------------------------


def test_layout_write_does_not_move_the_graph_or_create_a_version(client: TestClient) -> None:
    tenant = _tenant(client)
    _apply(client, tenant, FIVE_OPS)
    before = _versions(client, tenant)

    first = client.put(
        f"/v1/architectures/{tenant['arc']}/layout",
        headers=tenant["headers"],
        json={"nodes": {"cmp_x": {"position": {"x": 1, "y": 2}, "size": {"width": 200, "height": 90}}}},
    )
    second = client.put(
        f"/v1/architectures/{tenant['arc']}/layout",
        headers=tenant["headers"],
        json={"lens": "network"},
    )

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["revision"] == 1
    assert second.json()["revision"] == 2
    assert list(second.json()["nodes"]) == ["cmp_x"]
    graph = client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=tenant["headers"]).json()
    assert graph["revision"] == 1
    assert _versions(client, tenant) == before


def test_per_user_layout_is_separate_from_the_shared_one(client: TestClient) -> None:
    tenant = _tenant(client)

    client.put(
        f"/v1/architectures/{tenant['arc']}/layout",
        headers=tenant["headers"],
        json={"lens": "architect"},
    )
    mine = client.put(
        f"/v1/architectures/{tenant['arc']}/layout?mine=true",
        headers=tenant["headers"],
        json={"lens": "cost"},
    )

    assert mine.status_code == 200
    assert mine.json()["shared"] is False
    assert mine.json()["lens"] == "cost"
    shared = client.get(f"/v1/architectures/{tenant['arc']}/layout", headers=tenant["headers"])
    assert shared.json()["lens"] == "architect"
    assert shared.json()["shared"] is True


# --- ui_schema -------------------------------------------------------------------------------


def test_view_is_a_tree_with_layout_fallbacks_and_absolute_icons(client: TestClient) -> None:
    tenant = _tenant(client)
    applied = _apply(client, tenant, FIVE_OPS)
    vpc = applied["idMap"]["vpc"]
    client.put(
        f"/v1/architectures/{tenant['arc']}/layout",
        headers=tenant["headers"],
        json={
            "nodes": {
                vpc: {"position": {"x": 40, "y": 60}, "size": {"width": 400, "height": 300}, "pinned": True}
            }
        },
    )

    res = client.get(f"/v1/architectures/{tenant['arc']}/view", headers=tenant["headers"])

    assert res.status_code == 200, res.text
    body = res.json()
    by_handle = {component["handle"]: component for component in body["components"]}
    assert body["revision"] == 1
    assert by_handle["orders-vpc"]["type"] == "container"
    assert by_handle["orders-vpc"]["children"]["childIds"] == [by_handle["private-a"]["id"]]
    assert by_handle["private-a"]["parent"] == {"parentId": vpc}
    assert by_handle["orders-vpc"]["ui"]["size"] == {"width": 400, "height": 300}
    assert by_handle["invoices"]["ui"]["size"] == {"width": 200.0, "height": 72.0}
    # The pinned VPC keeps its box; the unplaced bucket is packed beside it, not at (0, 0).
    assert by_handle["invoices"]["ui"]["position"]["x"] > by_handle["orders-vpc"]["ui"]["position"]["x"]
    assert by_handle["invoices"]["ui"]["absolutePosition"] != {"x": 0.0, "y": 0.0}
    assert by_handle["orders-vpc"]["resource"]["cidr_block"] == "10.0.0.0/16"
    assert by_handle["invoices"]["iconUrl"].startswith("http")
    assert body["connections"][0]["label"] == "writes_to"


def test_form_schema_merges_the_kind_contract(client: TestClient) -> None:
    tenant = _tenant(client)

    res = client.get(f"/v1/architectures/{tenant['arc']}/view/kinds/aws_vpc", headers=tenant["headers"])

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["typeKey"] == "aws_vpc"
    assert body["jsonSchema"]["type"] == "object"
    assert "cidr_block" in body["fields"]
    assert body["fieldOrder"]


# --- realtime --------------------------------------------------------------------------------


def test_ticket_then_graph_patched_on_apply(client: TestClient) -> None:
    tenant = _tenant(client)
    ticket = client.post("/v1/ws/ticket", headers=tenant["headers"], json={"architecture": tenant["arc"]})
    assert ticket.status_code == 200, ticket.text
    assert ticket.json()["ttlSeconds"] == 60

    with client.websocket_connect(f"/v1/ws?ticket={ticket.json()['ticket']}") as socket:
        hello = socket.receive_json()
        assert hello["type"] == "hello"
        assert hello["architectures"] == [tenant["arc"]]

        _apply(client, tenant, FIVE_OPS)

        message = socket.receive_json()
        assert message["type"] == "graph.patched"
        assert message["revision"] == 1
        assert message["architectureId"] == tenant["arc"]
        assert message["payload"]["changedIds"]["components"]
        assert message["id"].startswith("evt_")


def test_a_bad_ticket_is_refused(client: TestClient) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/v1/ws?ticket=not-a-ticket"),
    ):
        pass


def test_a_ticket_only_covers_its_architecture(client: TestClient) -> None:
    tenant = _tenant(client)
    other = _tenant(client)
    ticket = client.post(
        "/v1/ws/ticket", headers=tenant["headers"], json={"architecture": tenant["arc"]}
    ).json()

    with client.websocket_connect(f"/v1/ws?ticket={ticket['ticket']}") as socket:
        socket.receive_json()
        socket.send_json({"type": "subscribe", "architectureId": other["arc"]})
        reply = socket.receive_json()
        assert reply["type"] == "error"
        assert "does not cover" in reply["message"]


def test_view_geometry_is_backend_packed_and_never_overlaps_siblings(client: TestClient) -> None:
    tenant = _tenant(client)
    _apply(client, tenant, FIVE_OPS)

    res = client.get(f"/v1/architectures/{tenant['arc']}/view", headers=tenant["headers"])

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["layoutMode"] == "auto"
    assert body["layoutRevision"] == 0
    assert body["layoutHash"].startswith("sha256:")
    assert res.headers["etag"] == f'"{body["layoutHash"]}"'
    assert body["bounds"]["width"] > 0 and body["bounds"]["height"] > 0

    by_parent: dict[str | None, list[dict[str, Any]]] = {}
    for component in body["components"]:
        assert component["ui"]["layout"]["margin"] >= 0
        assert component["ui"]["layout"]["padding"]["top"] >= 0
        parent = component["parent"]["parentId"] if component["parent"] else None
        by_parent.setdefault(parent, []).append(component)

    def box(component: dict[str, Any]) -> tuple[float, float, float, float]:
        position = component["ui"]["absolutePosition"]
        size = component["ui"]["size"]
        return (
            position["x"],
            position["y"],
            position["x"] + size["width"],
            position["y"] + size["height"],
        )

    for siblings in by_parent.values():
        for index, first in enumerate(siblings):
            for second in siblings[index + 1 :]:
                one, two = box(first), box(second)
                assert one[2] <= two[0] or two[2] <= one[0] or one[3] <= two[1] or two[3] <= one[1], (
                    first["handle"],
                    second["handle"],
                )

    # A child sits inside the parent's outer box, with the backend padding applied.
    parent = next(item for item in body["components"] if item["handle"] == "orders-vpc")
    child_id = parent["children"]["childIds"][0]
    child = next(item for item in body["components"] if item["id"] == child_id)
    parent_box, child_box = box(parent), box(child)
    assert parent_box[0] <= child_box[0] and parent_box[1] <= child_box[1]
    assert child_box[2] <= parent_box[2] and child_box[3] <= parent_box[3]
    assert child["ui"]["absolutePosition"]["x"] >= parent["ui"]["absolutePosition"]["x"] + 24
    assert child["ui"]["absolutePosition"]["y"] >= parent["ui"]["absolutePosition"]["y"] + 48

    stored = client.get(
        f"/v1/architectures/{tenant['arc']}/view?layout=stored", headers=tenant["headers"]
    ).json()
    assert stored["layoutMode"] == "stored"
    assert stored["layoutHash"] is None
    invoices = next(item for item in stored["components"] if item["handle"] == "invoices")
    assert invoices["ui"]["position"] == {"x": 0.0, "y": 0.0}
