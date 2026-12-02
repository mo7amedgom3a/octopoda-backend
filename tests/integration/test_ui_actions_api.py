"""Canvas actions and the component record against a real Postgres."""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import create_app

PREFIX = "uiact-"
EMAIL = "dev+uiact"


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM layout.layouts LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="database not available")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    settings = get_settings().model_copy(update={"realtime_enabled": False})
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        tables = (
            "layout.layouts",
            "warehouse.conflicts",
            "warehouse.proposals",
            "warehouse.provenance",
            "warehouse.revisions",
            "warehouse.change_sets",
            "warehouse.connection_revisions",
            "warehouse.component_revisions",
            "warehouse.connections",
            "warehouse.components",
            "warehouse.graph_heads",
            "versions.version_evidence",
            "versions.versions",
            "core.outbox_events",
            "core.idempotency_keys",
            "audit.events",
            "sync.sync_attempts",
            "sync.adapter_states",
            "projects.architectures",
            "projects.projects",
            "identity.api_tokens",
            "identity.memberships",
        )
        statements = [f"DELETE FROM {table} WHERE org_id IN ({orgs})" for table in tables]  # noqa: S608
        statements += [
            f"DELETE FROM identity.memberships WHERE user_id IN ({users})",  # noqa: S608
            f"DELETE FROM identity.organizations WHERE id IN ({orgs})",  # noqa: S608
            f"DELETE FROM identity.users WHERE id IN ({users})",  # noqa: S608
        ]
        parameters = {"org_pattern": f"{PREFIX}%", "user_pattern": f"{EMAIL}%@octopoda.local"}
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


def _tenant(client: TestClient) -> dict[str, Any]:
    email = f"{EMAIL}{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    slug = f"{PREFIX}{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "Canvas", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{slug}/projects", headers=headers, json={"name": "Orders"}).json()
    arc = client.post(
        f"/v1/projects/{project['id']}/architectures", headers=headers, json={"name": "canvas"}
    ).json()
    return {"headers": headers, "org": org, "project": project, "arc": arc["id"]}


def _act(
    client: TestClient, tenant: dict[str, Any], base: int, actions: list[dict[str, Any]], **kw: Any
) -> Any:
    headers = dict(tenant["headers"])
    if not kw.pop("no_key", False):
        headers["Idempotency-Key"] = kw.pop("key", None) or uuid.uuid4().hex
    return client.post(
        f"/v1/architectures/{tenant['arc']}/ui/actions",
        headers=kw.pop("as_headers", headers),
        json={"baseRevision": base, "actions": actions, **kw},
    )


def _seed(client: TestClient, tenant: dict[str, Any]) -> dict[str, Any]:
    res = _act(
        client,
        tenant,
        0,
        [
            {
                "type": "add",
                "ref": "v",
                "kind": "aws_vpc",
                "handle": "main",
                "config": {"cidr_block": "10.0.0.0/16"},
            },
            {
                "type": "add",
                "ref": "s",
                "kind": "aws_subnet",
                "parentId": "v",
                "config": {"cidr_block": "10.0.1.0/24"},
            },
            {
                "type": "add",
                "ref": "f",
                "kind": "aws_lambda_function",
                "handle": "orders",
                "parentId": "s",
                "config": {"memory_size": 1024},
                "position": {"x": 40, "y": 60},
            },
            {"type": "add", "ref": "b", "kind": "aws_s3_bucket", "handle": "invoices"},
            {
                "type": "connect",
                "ref": "e",
                "fromId": "f",
                "toId": "b",
                "intent": "writes_to",
                "actions": ["s3:PutObject"],
            },
        ],
    )
    assert res.status_code == 200, res.text
    return dict(res.json())


def test_add_connect_and_position_in_one_batch(client: TestClient) -> None:
    tenant = _tenant(client)
    body = _seed(client, tenant)
    assert body["applied"] and body["revision"] == 1
    assert set(body["idMap"]) == {"v", "s", "f", "b", "e"}
    assert body["idMap"]["e"].startswith("edg_") and body["idMap"]["f"].startswith("cmp_")
    assert body["changeSetId"].startswith("cs_")
    assert body["layoutRevision"] >= 1 and body["placed"] == [body["idMap"]["f"]]
    assert [op["actionIndex"] for op in body["ops"]] == [0, 1, 2, 3, 4]

    view = client.get(
        f"/v1/architectures/{tenant['arc']}/view?layout=stored", headers=tenant["headers"]
    ).json()
    handles = {
        component["resource"].get("handle") or component.get("handle") for component in view["components"]
    }
    assert view["revision"] == 1 and len(view["components"]) == 4 and handles


def test_position_only_never_bumps_the_revision(client: TestClient) -> None:
    tenant = _tenant(client)
    body = _seed(client, tenant)
    moved = _act(
        client,
        tenant,
        1,
        [{"type": "position", "componentId": body["idMap"]["b"], "x": 300, "y": 10}],
        no_key=True,
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["revision"] == 1 and moved.json()["layoutRevision"] == body["layoutRevision"] + 1


def test_positions_are_honoured_by_the_view(client: TestClient) -> None:
    """Regression: placements were stored under raw UUIDs, which the view never read."""
    tenant = _tenant(client)
    body = _seed(client, tenant)
    moved = _act(
        client,
        tenant,
        1,
        [{"type": "position", "componentId": body["idMap"]["b"], "x": 300, "y": 10}],
        no_key=True,
    )
    assert moved.status_code == 200, moved.text
    layout = client.get(f"/v1/architectures/{tenant['arc']}/layout", headers=tenant["headers"]).json()
    assert body["idMap"]["b"] in layout["nodes"] and body["idMap"]["f"] in layout["nodes"]
    view = client.get(f"/v1/architectures/{tenant['arc']}/view", headers=tenant["headers"]).json()
    by_id = {component["id"]: component["ui"] for component in view["components"]}
    assert by_id[body["idMap"]["b"]]["position"] == {"x": 300.0, "y": 10.0}
    assert by_id[body["idMap"]["b"]]["pinned"] is True
    assert by_id[body["idMap"]["f"]]["position"] == {"x": 40.0, "y": 60.0}


def test_dry_run_validates_without_writing(client: TestClient) -> None:
    tenant = _tenant(client)
    body = _seed(client, tenant)
    update = [{"type": "update", "componentId": body["idMap"]["f"], "config": {"memory_size": 2048}}]
    dry = _act(client, tenant, 1, update, dryRun=True, no_key=True)
    assert dry.status_code == 200, dry.text
    assert dry.json()["applied"] is False and dry.json()["dryRun"] is True
    record = client.get(
        f"/v1/architectures/{tenant['arc']}/components/{body['idMap']['f']}/ui", headers=tenant["headers"]
    ).json()
    assert record["config"]["overrides"]["memory_size"] == 1024  # nothing written


def test_stale_invalid_and_missing_key(client: TestClient) -> None:
    tenant = _tenant(client)
    body = _seed(client, tenant)
    update = [{"type": "update", "componentId": body["idMap"]["f"], "config": {"memory_size": 2048}}]
    stale = _act(client, tenant, 0, update)
    assert stale.status_code == 409
    assert stale.json()["errorCode"] == "OCTO_WH_409_STALE_REVISION"

    invalid = _act(
        client,
        tenant,
        1,
        [
            {"type": "add", "ref": "x", "kind": "aws_s3_bucket", "handle": "logs"},
            {"type": "add", "ref": "y", "kind": "aws_lambda_function", "parentId": "x"},
        ],
    )
    assert invalid.status_code == 400
    assert invalid.json()["issues"][0]["actionIndex"] == 1
    assert invalid.json()["issues"][0]["code"].startswith("OCTO_WH_400")

    intent = _act(
        client, tenant, 1, [{"type": "connect", "fromId": body["idMap"]["f"], "toId": body["idMap"]["b"]}]
    )
    assert intent.status_code == 400 and intent.json()["issues"][0]["code"] == "OCTO_UI_400_INTENT_REQUIRED"

    assert _act(client, tenant, 1, update, no_key=True).status_code == 422


def test_edit_move_disconnect_remove_and_replay(client: TestClient) -> None:
    tenant = _tenant(client)
    ids = _seed(client, tenant)["idMap"]
    key = uuid.uuid4().hex
    edit = [
        {
            "type": "update",
            "componentId": ids["f"],
            "config": {"memory_size": 2048, "timeout": 60},
            "name": "Orders API",
        },
        {
            "type": "add",
            "ref": "s2",
            "kind": "aws_subnet",
            "parentId": ids["v"],
            "config": {"cidr_block": "10.0.2.0/24"},
        },
        {"type": "move", "componentId": ids["f"], "parentId": "s2"},
        {"type": "disconnect", "connectionId": ids["e"]},
    ]
    first = _act(client, tenant, 1, edit, key=key)
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == 2
    replay = _act(client, tenant, 1, edit, key=key)
    assert replay.status_code == 200, replay.text
    assert replay.json()["changeSetId"] == first.json()["changeSetId"]
    assert replay.json()["idMap"]["s2"] == first.json()["idMap"]["s2"]
    different = _act(client, tenant, 1, edit[:1], key=key)
    assert different.status_code == 409

    record = client.get(
        f"/v1/architectures/{tenant['arc']}/components/{ids['f']}/ui", headers=tenant["headers"]
    ).json()
    assert record["component"]["name"] == "Orders API"
    assert record["component"]["parent"]["id"] == first.json()["idMap"]["s2"]
    assert record["config"]["overrides"] == {"memory_size": 2048, "timeout": 60}
    assert record["connections"]["outbound"] == []

    removed = _act(client, tenant, 2, [{"type": "remove", "componentId": ids["v"], "withChildren": True}])
    assert removed.status_code == 200, removed.text
    view = client.get(
        f"/v1/architectures/{tenant['arc']}/view?layout=stored", headers=tenant["headers"]
    ).json()
    assert [c["resource"].get("bucket", c.get("id")) for c in view["components"]] and len(
        view["components"]
    ) == 1


def test_component_record(client: TestClient) -> None:
    tenant = _tenant(client)
    ids = _seed(client, tenant)["idMap"]
    record = client.get(
        f"/v1/architectures/{tenant['arc']}/components/{ids['f']}/ui", headers=tenant["headers"]
    ).json()
    assert record["revision"] == 1
    assert record["component"]["handle"] == "orders" and record["component"]["kind"] == "aws_lambda_function"
    assert record["component"]["parent"]["kind"] == "aws_subnet"
    assert record["config"]["effective"]["memory_size"] == 1024
    assert record["config"]["effective"]["timeout"] == record["config"]["defaults"]["timeout"]
    assert record["form"]["typeKey"] == "aws_lambda_function"
    provenance = {entry["path"]: entry for entry in record["provenance"]}
    assert provenance and all(
        entry["source"] == "canvas" and entry["authority"] == "user" for entry in provenance.values()
    )
    assert all(entry["changeSetId"].startswith("cs_") for entry in provenance.values())
    outbound = record["connections"]["outbound"][0]
    assert (
        outbound["id"] == ids["e"]
        and outbound["peerHandle"] == "invoices"
        and outbound["intent"] == "writes_to"
    )
    assert record["badges"]["findings"]["total"] == 0
    actions = record["actions"]
    assert actions["canEdit"] is True
    assert {"aws_s3_bucket", "aws_sqs_queue"} <= {target["kind"] for target in actions["connectTargets"]}

    subnet = client.get(
        f"/v1/architectures/{tenant['arc']}/components/{ids['s']}/ui", headers=tenant["headers"]
    ).json()
    assert "aws_lambda_function" in subnet["actions"]["allowedChildKinds"]
    assert subnet["actions"]["removable"] is False  # it has a child
    assert subnet["children"][0]["handle"] == "orders"

    assert (
        client.get(
            f"/v1/architectures/{tenant['arc']}/components/cmp_nope/ui", headers=tenant["headers"]
        ).status_code
        == 404
    )


def test_permissions_and_tenancy(client: TestClient) -> None:
    tenant = _tenant(client)
    ids = _seed(client, tenant)["idMap"]
    created = client.post(
        f"/v1/orgs/{tenant['org']['slug']}/tokens",
        headers=tenant["headers"],
        json={"name": "reader", "kind": "ci", "scopes": ["arch:read"]},
    ).json()
    reader = {"Authorization": f"Bearer {created['secret']}", "Idempotency-Key": uuid.uuid4().hex}
    update = [{"type": "update", "componentId": ids["f"], "config": {"memory_size": 128}}]
    assert _act(client, tenant, 1, update, as_headers=reader).status_code == 403
    record = client.get(f"/v1/architectures/{tenant['arc']}/components/{ids['f']}/ui", headers=reader)
    assert record.status_code == 200 and record.json()["actions"]["canEdit"] is False
    other = _tenant(client)
    assert (
        _act(client, tenant, 1, update, as_headers={**other["headers"], "Idempotency-Key": "k"}).status_code
        == 404
    )
