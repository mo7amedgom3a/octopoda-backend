"""Warehouse API against a real Postgres (skipped when the migrated DB is unavailable).

Covers the change-set contract end to end: atomic apply, replay, stale bases, rejected change sets,
graph/component reads with provenance, tenant isolation and the proposal flow. Every org these
tests create is slugged ``wh-…`` and purged afterwards, so the dev database stays tidy.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM warehouse.change_sets LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="warehouse schema not available")

_ORG_PATTERN = "wh-%"
_USER_PATTERN = "dev+wh%@octopoda.local"


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:  # runs lifespan -> DB engine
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
        parameters = {"org_pattern": _ORG_PATTERN, "user_pattern": _USER_PATTERN}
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
    email = f"dev+wh{uuid.uuid4().hex[:10]}@octopoda.local"
    res = client.post("/v1/auth/dev-token", json={"email": email})
    assert res.status_code == 200, res.text
    return res.json()


def _new_org(client: TestClient, token: str) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:10]
    res = client.post(
        "/v1/orgs",
        json={"name": f"Warehouse tenant {suffix}", "slug": f"wh-{suffix}"},
        headers=_auth(token),
    )
    assert res.status_code == 201, res.text
    return res.json()["organization"]


def _new_project(client: TestClient, token: str, org: dict[str, Any]) -> dict[str, Any]:
    res = client.post(
        f"/v1/orgs/{org['slug']}/projects",
        json={"name": f"Orders {uuid.uuid4().hex[:6]}"},
        headers=_auth(token),
    )
    assert res.status_code == 201, res.text
    return res.json()


def _new_architecture(client: TestClient, token: str, project: dict[str, Any]) -> dict[str, Any]:
    res = client.post(
        f"/v1/projects/{project['id']}/architectures",
        json={"name": f"api {uuid.uuid4().hex[:6]}"},
        headers=_auth(token),
    )
    assert res.status_code == 201, res.text
    return res.json()


def _tenant(client: TestClient) -> dict[str, Any]:
    """A fresh owner with one project and one architecture."""
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)
    architecture = _new_architecture(client, owner["accessToken"], project)
    return {
        "owner": owner,
        "token": owner["accessToken"],
        "org": org,
        "project": project,
        "architecture": architecture,
        "arc": architecture["id"],
    }


def _five_ops() -> list[dict[str, Any]]:
    return [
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
                "handle": "orders-private-a",
                "kind": "aws_subnet",
                "parentId": "vpc",
                "overrides": {
                    "cidr_block": "10.0.1.0/24",
                    "availability_zone": "me-central-1a",
                },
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


def _body(ops: list[dict[str, Any]], *, base: int = 0, source: str = "dsl") -> dict[str, Any]:
    return {"baseRevision": base, "source": {"component": source}, "ops": ops}


def _submit(
    client: TestClient,
    tenant: dict[str, Any],
    payload: dict[str, Any],
    *,
    key: str | None = None,
    token: str | None = None,
):
    headers = _auth(token or tenant["token"])
    headers["Idempotency-Key"] = key or uuid.uuid4().hex
    return client.post(f"/v1/architectures/{tenant['arc']}/change-sets", json=payload, headers=headers)


def _graph(client: TestClient, tenant: dict[str, Any]) -> dict[str, Any]:
    res = client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=_auth(tenant["token"]))
    assert res.status_code == 200, res.text
    return res.json()


def _scalar(sql: str, **params: Any) -> Any:
    async def run() -> Any:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                return await conn.scalar(sa.text(sql), params)
        finally:
            await engine.dispose()

    return asyncio.run(run())


# --- apply -----------------------------------------------------------------------------------


def test_five_op_change_set_applies_atomically(client: TestClient) -> None:
    tenant = _tenant(client)

    res = _submit(client, tenant, _body(_five_ops()))

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["revision"] == 1
    assert body["changeSet"]["status"] == "applied"
    assert set(body["idMap"]) == {"vpc", "subnet", "api", "bucket", "e1"}
    assert body["idMap"]["vpc"].startswith("cmp_")
    assert body["idMap"]["e1"].startswith("edg_")

    graph = _graph(client, tenant)
    assert graph["revision"] == 1
    assert {component["handle"] for component in graph["components"]} == {
        "orders-vpc",
        "orders-private-a",
        "orders-api",
        "invoices",
    }
    assert len(graph["connections"]) == 1
    subnet = next(item for item in graph["components"] if item["handle"] == "orders-private-a")
    assert subnet["parentId"] == body["idMap"]["vpc"]

    change_set_id = body["changeSet"]["id"]
    stored = client.get(f"/v1/change-sets/{change_set_id}", headers=_auth(tenant["token"]))
    assert stored.status_code == 200
    assert stored.json()["appliedRevision"] == 1
    assert stored.json()["baseRevision"] == 0

    revision_row = _scalar(
        "SELECT count(*) FROM warehouse.revisions WHERE change_set_id = :cs",
        cs=_uuid(stored.json()["id"], "cs"),
    )
    assert revision_row == 1
    outbox = _scalar(
        "SELECT event_type FROM core.outbox_events WHERE architecture_id = :arch "
        "ORDER BY occurred_at DESC LIMIT 1",
        arch=_uuid(tenant["arc"], "arc"),
    )
    assert outbox == "change_set.status"


def test_replay_returns_the_original_result(client: TestClient) -> None:
    tenant = _tenant(client)
    key = uuid.uuid4().hex

    first = _submit(client, tenant, _body(_five_ops()), key=key)
    second = _submit(client, tenant, _body(_five_ops()), key=key)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["revision"] == 1
    assert second.json()["changeSet"]["id"] == first.json()["changeSet"]["id"]
    assert second.json()["idMap"] == first.json()["idMap"]
    assert _graph(client, tenant)["revision"] == 1


def test_same_key_with_a_different_body_is_an_idempotency_mismatch(client: TestClient) -> None:
    tenant = _tenant(client)
    key = uuid.uuid4().hex
    _submit(client, tenant, _body(_five_ops()), key=key)

    res = _submit(
        client,
        tenant,
        _body(
            [
                {
                    "op": "component.add",
                    "component": {"handle": "other-vpc", "kind": "aws_vpc"},
                }
            ]
        ),
        key=key,
    )

    assert res.status_code == 409
    assert res.json()["error"]["code"] == "OCTO_WH_409_IDEMPOTENCY_MISMATCH"


def test_stale_base_revision_reports_the_current_revision_and_paths(client: TestClient) -> None:
    tenant = _tenant(client)
    _submit(client, tenant, _body(_five_ops()))

    res = _submit(
        client,
        tenant,
        _body([{"op": "component.add", "component": {"handle": "late", "kind": "aws_vpc"}}]),
    )

    assert res.status_code == 409
    error = res.json()["error"]
    assert error["code"] == "OCTO_WH_409_STALE_REVISION"
    assert error["details"]["currentRevision"] == 1
    assert error["details"]["paths"]
    assert _graph(client, tenant)["revision"] == 1


def test_a_failing_op_applies_nothing(client: TestClient) -> None:
    tenant = _tenant(client)
    _submit(client, tenant, _body(_five_ops()))
    bucket = next(item for item in _graph(client, tenant)["components"] if item["handle"] == "invoices")
    # a bucket cannot become the parent of a Lambda
    res = _submit(
        client,
        tenant,
        _body(
            [
                {
                    "op": "component.add",
                    "component": {
                        "handle": "nested-api",
                        "kind": "aws_lambda_function",
                        "parentId": bucket["id"],
                    },
                }
            ],
            base=1,
        ),
    )

    assert res.status_code == 400
    error = res.json()["error"]
    assert error["code"] == "OCTO_WH_400_INVALID_PARENT"
    assert error["details"]["issues"]
    assert _graph(client, tenant)["revision"] == 1


def test_unknown_kind_is_rejected(client: TestClient) -> None:
    tenant = _tenant(client)
    res = _submit(
        client,
        tenant,
        _body([{"op": "component.add", "component": {"handle": "ufo", "kind": "aws_ufo"}}]),
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "OCTO_WH_400_INVALID_KIND"


def test_retype_classifies_a_generic_component_in_place(client: TestClient) -> None:
    """A7's op: an imported `generic` becomes a catalog kind; id, handle and overrides are kept."""
    tenant = _tenant(client)
    added = _submit(
        client,
        tenant,
        _body(
            [
                {
                    "op": "component.add",
                    "component": {"handle": "invoices", "kind": "generic", "overrides": {"bucket": "inv"}},
                }
            ]
        ),
    )
    assert added.status_code == 200, added.text
    before = next(item for item in _graph(client, tenant)["components"] if item["handle"] == "invoices")
    retype = {
        "op": "component.retype",
        "targetId": before["id"],
        "kind": "aws_s3_bucket",
        "previous": "generic",
    }
    res = _submit(client, tenant, _body([retype], base=added.json()["revision"]))
    assert res.status_code == 200, res.text
    after = next(item for item in _graph(client, tenant)["components"] if item["handle"] == "invoices")
    assert after["id"] == before["id"] and after["kind"] == "aws_s3_bucket"
    assert after["overrides"] == {"bucket": "inv"}

    unknown = {"op": "component.retype", "targetId": before["id"], "kind": "aws_ufo"}
    rejected = _submit(client, tenant, _body([unknown], base=res.json()["revision"]))
    assert rejected.status_code == 400
    assert rejected.json()["error"]["code"] == "OCTO_WH_400_INVALID_KIND"


def test_layout_update_is_rejected_and_names_its_owner(client: TestClient) -> None:
    tenant = _tenant(client)
    res = _submit(
        client,
        tenant,
        _body(
            [
                {
                    "op": "layout.update",
                    "viewId": "default",
                    "targetId": "cmp_01M8KR8G5SE62RMRX0X5ZCNAD1",
                    "patch": {},
                }
            ]
        ),
    )
    assert res.status_code == 400
    error = res.json()["error"]
    assert error["code"] == "OCTO_WH_400_INVALID_OP"
    assert "layout" in error["message"]
    assert _graph(client, tenant)["revision"] == 0


def test_removing_a_component_soft_deletes_its_edges(client: TestClient) -> None:
    tenant = _tenant(client)
    applied = _submit(client, tenant, _body(_five_ops())).json()
    api_id = applied["idMap"]["api"]

    res = _submit(
        client,
        tenant,
        _body([{"op": "component.remove", "targetId": api_id}], base=1),
    )

    assert res.status_code == 200, res.text
    assert res.json()["revision"] == 2
    graph = _graph(client, tenant)
    assert graph["revision"] == 2
    assert api_id not in {component["id"] for component in graph["components"]}
    assert {c["handle"] for c in graph["components"]} == {
        "orders-vpc",
        "orders-private-a",
        "invoices",
    }
    assert graph["connections"] == []


# --- tenancy and auth ------------------------------------------------------------------------


def test_cross_tenant_architecture_is_404(client: TestClient) -> None:
    tenant = _tenant(client)
    outsider = _sign_in(client)

    res = _submit(client, {**tenant, "token": outsider["accessToken"]}, _body(_five_ops()))

    assert res.status_code == 404
    # the architecture is resolved by the projects port, whose code names the failing resource
    assert res.json()["error"]["code"] in {"OCTO_WH_404_NOT_FOUND", "OCTO_PRJ_404_ARCH_NOT_FOUND"}


def test_malformed_architecture_id_is_404(client: TestClient) -> None:
    tenant = _tenant(client)
    res = client.get("/v1/architectures/not-an-id/graph", headers=_auth(tenant["token"]))
    assert res.status_code == 404


def test_viewer_cannot_submit(client: TestClient) -> None:
    tenant = _tenant(client)
    viewer = _sign_in(client)
    _add_membership(tenant["org"]["id"], viewer["actor"]["id"], "viewer")

    res = _submit(client, {**tenant, "token": viewer["accessToken"]}, _body(_five_ops()))

    assert res.status_code == 403
    assert res.json()["error"]["code"] == "OCTO_WH_403_FORBIDDEN"


def test_pinned_token_cannot_reach_another_project(client: TestClient) -> None:
    tenant = _tenant(client)
    other = _new_project(client, tenant["token"], tenant["org"])
    pinned = _token(
        client,
        tenant["token"],
        tenant["org"]["slug"],
        scopes=["arch:read", "arch:write"],
        project_ids=[other["id"]],
    )

    res = _submit(client, tenant, _body(_five_ops()), token=pinned)

    assert res.status_code == 404
    assert res.json()["error"]["code"] == "OCTO_WH_404_NOT_FOUND"


def test_missing_idempotency_key_is_422(client: TestClient) -> None:
    tenant = _tenant(client)
    res = client.post(
        f"/v1/architectures/{tenant['arc']}/change-sets",
        json=_body(_five_ops()),
        headers=_auth(tenant["token"]),
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "OCTO_WH_422_SCHEMA"


# --- reads -----------------------------------------------------------------------------------


def test_validate_is_a_dry_run(client: TestClient) -> None:
    tenant = _tenant(client)
    res = client.post(
        f"/v1/architectures/{tenant['arc']}/change-sets/validate",
        json=_body(_five_ops()),
        headers=_auth(tenant["token"]),
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["currentRevision"] == 0
    assert _graph(client, tenant)["revision"] == 0
    assert (
        _scalar(
            "SELECT count(*) FROM warehouse.change_sets WHERE architecture_id = :arch",
            arch=_uuid(tenant["arc"], "arc"),
        )
        == 0
    )


def test_component_record_carries_provenance(client: TestClient) -> None:
    tenant = _tenant(client)
    applied = _submit(client, tenant, _body(_five_ops())).json()
    component_id = applied["idMap"]["api"]

    res = client.get(
        f"/v1/architectures/{tenant['arc']}/components/{component_id}",
        headers=_auth(tenant["token"]),
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["handle"] == "orders-api"
    assert body["canonicalKind"] == "serverless_function"
    assert body["category"] == "compute"
    assert body["provenance"]
    assert body["provenance"][0]["path"] == "/"
    assert body["provenance"][0]["authority"] == "user"
    assert body["provenance"][0]["source"] == "dsl"
    assert body["provenance"][0]["changeSetId"] == applied["changeSet"]["id"]


def test_component_from_another_architecture_is_404(client: TestClient) -> None:
    tenant = _tenant(client)
    _submit(client, tenant, _body(_five_ops()))
    other = _tenant(client)
    _submit(client, other, _body(_five_ops()))
    foreign = _graph(client, other)["components"][0]["id"]

    res = client.get(
        f"/v1/architectures/{tenant['arc']}/components/{foreign}",
        headers=_auth(tenant["token"]),
    )
    assert res.status_code == 404


# --- proposals --------------------------------------------------------------------------------


def test_agent_token_can_propose_but_not_accept(client: TestClient) -> None:
    tenant = _tenant(client)
    agent = _token(client, tenant["token"], tenant["org"]["slug"], kind="mcp")

    created = _propose(client, tenant, agent)

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["proposal"]["status"] == "open"
    assert body["changeSet"]["status"] == "validated"
    assert body["proposal"]["diff"]["added"] == [
        "invoices",
        "orders-api",
        "orders-private-a",
        "orders-vpc",
    ]
    assert _graph(client, tenant)["revision"] == 0

    denied = client.post(
        f"/v1/proposals/{body['proposal']['id']}/accept",
        headers=_auth(agent),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "OCTO_WH_403_FORBIDDEN"


def test_person_accepts_and_the_revision_moves(client: TestClient) -> None:
    tenant = _tenant(client)
    created = _propose(client, tenant, tenant["token"]).json()

    res = client.post(f"/v1/proposals/{created['proposal']['id']}/accept", headers=_auth(tenant["token"]))

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["proposal"]["status"] == "accepted"
    assert body["revision"] == 1
    assert _graph(client, tenant)["revision"] == 1
    assert body["proposal"]["impact"]["blastRadius"]


def test_reject_requires_a_reason_and_keeps_the_change_set(client: TestClient) -> None:
    tenant = _tenant(client)
    created = _propose(client, tenant, tenant["token"]).json()
    proposal_id = created["proposal"]["id"]

    missing = client.post(f"/v1/proposals/{proposal_id}/reject", json={}, headers=_auth(tenant["token"]))
    assert missing.status_code == 422

    res = client.post(
        f"/v1/proposals/{proposal_id}/reject",
        json={"reason": "not this quarter"},
        headers=_auth(tenant["token"]),
    )
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "rejected"
    assert res.json()["decisionReason"] == "not this quarter"

    change_set = client.get(f"/v1/change-sets/{created['changeSet']['id']}", headers=_auth(tenant["token"]))
    assert change_set.json()["status"] == "rejected"


def test_stale_proposal_cannot_be_accepted(client: TestClient) -> None:
    tenant = _tenant(client)
    created = _propose(client, tenant, tenant["token"]).json()
    _submit(client, tenant, _body(_five_ops()))  # moves the head

    res = client.post(f"/v1/proposals/{created['proposal']['id']}/accept", headers=_auth(tenant["token"]))

    assert res.status_code == 409
    assert res.json()["error"]["code"] == "OCTO_WH_409_STALE_REVISION"


def _seed_two(client: TestClient, tenant: dict[str, Any]) -> dict[str, str]:
    """Two independent buckets at revision 1; returns handle → component id."""
    res = _submit(
        client,
        tenant,
        _body(
            [
                {"op": "component.add", "component": {"handle": "alpha", "kind": "aws_s3_bucket"}},
                {"op": "component.add", "component": {"handle": "beta", "kind": "aws_s3_bucket"}},
            ]
        ),
    )
    assert res.status_code == 200, res.text
    return {item["handle"]: item["id"] for item in _graph(client, tenant)["components"]}


def _tag(component_id: str, value: str) -> dict[str, Any]:
    return {"op": "component.update", "targetId": component_id, "path": "/tags/team", "value": value}


def _propose_ops(client: TestClient, tenant: dict[str, Any], ops: list[dict[str, Any]], *, base: int):
    return client.post(
        f"/v1/architectures/{tenant['arc']}/proposals",
        json={"baseRevision": base, "source": {"component": "agent"}, "title": "tag it", "ops": ops},
        headers=_auth(tenant["token"]),
    )


def test_a_proposal_untouched_by_later_edits_is_rebased_and_accepted(client: TestClient) -> None:
    tenant = _tenant(client)
    ids = _seed_two(client, tenant)
    created = _propose_ops(client, tenant, [_tag(ids["alpha"], "orders")], base=1)
    assert created.status_code == 201, created.text
    # Someone edits another component on the canvas: the head moves to 2.
    assert (
        _submit(client, tenant, _body([_tag(ids["beta"], "web")], base=1, source="canvas")).status_code == 200
    )

    change_set = client.get(
        f"/v1/change-sets/{created.json()['changeSet']['id']}", headers=_auth(tenant["token"])
    )
    assert change_set.json()["baseRevision"] == 2  # rebased when the head moved
    synced = _scalar(
        "SELECT payload->'sync'->>'state' FROM core.outbox_events "
        "WHERE event_type = 'proposal.updated' AND payload->>'proposalId' = :pid",
        pid=created.json()["proposal"]["id"],
    )
    assert synced == "rebased"

    res = client.post(
        f"/v1/proposals/{created.json()['proposal']['id']}/accept", headers=_auth(tenant["token"])
    )
    assert res.status_code == 200, res.text
    assert res.json()["revision"] == 3


def test_a_proposal_overlapping_later_edits_goes_stale(client: TestClient) -> None:
    tenant = _tenant(client)
    ids = _seed_two(client, tenant)
    created = _propose_ops(client, tenant, [_tag(ids["alpha"], "orders")], base=1)
    assert (
        _submit(client, tenant, _body([_tag(ids["alpha"], "web")], base=1, source="canvas")).status_code
        == 200
    )

    synced = _scalar(
        "SELECT payload->'sync'->>'state' FROM core.outbox_events "
        "WHERE event_type = 'proposal.updated' AND payload->>'proposalId' = :pid",
        pid=created.json()["proposal"]["id"],
    )
    assert synced == "stale"
    res = client.post(
        f"/v1/proposals/{created.json()['proposal']['id']}/accept", headers=_auth(tenant["token"])
    )
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "OCTO_WH_409_STALE_REVISION"
    assert "/tags/team" in res.json()["error"]["details"]["paths"]


def test_proposing_on_an_old_base_rebases_or_refuses(client: TestClient) -> None:
    tenant = _tenant(client)
    ids = _seed_two(client, tenant)
    assert (
        _submit(client, tenant, _body([_tag(ids["beta"], "web")], base=1, source="canvas")).status_code == 200
    )

    clean = _propose_ops(client, tenant, [_tag(ids["alpha"], "orders")], base=1)
    assert clean.status_code == 201, clean.text
    assert clean.json()["changeSet"]["baseRevision"] == 2

    overlapping = _propose_ops(client, tenant, [_tag(ids["beta"], "data")], base=1)
    assert overlapping.status_code == 409
    assert overlapping.json()["error"]["code"] == "OCTO_WH_409_STALE_REVISION"


# --- extra helpers ---------------------------------------------------------------------------


def _propose(client: TestClient, tenant: dict[str, Any], token: str):
    return client.post(
        f"/v1/architectures/{tenant['arc']}/proposals",
        json={
            "baseRevision": 0,
            "source": {"component": "mcp" if token != tenant["token"] else "canvas"},
            "title": "Add the orders stack",
            "rationale": "the demo",
            "ops": _five_ops(),
        },
        headers=_auth(token),
    )


def _token(
    client: TestClient,
    token: str,
    org_slug: str,
    *,
    scopes: list[str] | None = None,
    project_ids: list[str] | None = None,
    kind: str = "ci",
) -> str:
    body: dict[str, Any] = {"name": f"tok {uuid.uuid4().hex[:6]}", "kind": kind}
    if scopes is not None:
        body["scopes"] = scopes
    if project_ids is not None:
        body["projectIds"] = project_ids
    res = client.post(f"/v1/orgs/{org_slug}/tokens", json=body, headers=_auth(token))
    assert res.status_code == 201, res.text
    return res.json()["secret"]


def _add_membership(org_public_id: str, user_public_id: str, role: str) -> None:
    async def run() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.text(
                        "INSERT INTO identity.memberships "
                        "(id, org_id, user_id, role, can_approve_proofs, created_at, updated_at) "
                        "VALUES (:id, :org_id, :user_id, :role, false, now(), now())"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "org_id": decode(org_public_id, IdPrefix.ORGANIZATION),
                        "user_id": decode(user_public_id, IdPrefix.USER),
                        "role": role,
                    },
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


def _uuid(public_id: str, prefix: str) -> uuid.UUID:
    return decode(public_id, IdPrefix(prefix))
