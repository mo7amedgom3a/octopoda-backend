"""MCP server against a real Postgres: protocol, scoped tokens, propose (never apply), audit."""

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

SETTINGS = get_settings().model_copy(update={"realtime_enabled": False, "mcp_calls_per_minute": 1000})


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT agent FROM agents.runs LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="schema not available")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(create_app(SETTINGS)) as test_client:
        yield test_client


@pytest.fixture(scope="module", autouse=True)
def _purge() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE 'mcp-%'"
        users = "SELECT id FROM identity.users WHERE email LIKE 'dev+mcp%@octopoda.local'"
        tables = (
            "agents.tool_calls",
            "warehouse.proposals",
            "warehouse.change_sets",
            "warehouse.graph_heads",
            "core.outbox_events",
            "audit.events",
            "sync.sync_attempts",
            "sync.adapter_states",
            "core.idempotency_keys",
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
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement))
        finally:
            await engine.dispose()

    asyncio.run(purge())


def _auth(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def _tenant(client: TestClient) -> dict[str, Any]:
    email = f"dev+mcp{uuid.uuid4().hex[:8]}@octopoda.local"
    token = client.post("/v1/auth/dev-token", json={"email": email}).json()["accessToken"]
    slug = f"mcp-{uuid.uuid4().hex[:10]}"
    assert client.post("/v1/orgs", headers=_auth(token), json={"name": slug, "slug": slug}).status_code == 201
    project = client.post(f"/v1/orgs/{slug}/projects", headers=_auth(token), json={"name": "Orders"}).json()
    architecture = client.post(
        f"/v1/projects/{project['id']}/architectures",
        headers=_auth(token),
        json={"name": "orders-api", "region": "us-east-1"},
    ).json()
    return {"token": token, "slug": slug, "project": project["id"], "arc": architecture["id"]}


def _api_token(client: TestClient, tenant: dict[str, Any], scopes: list[str]) -> str:
    created = client.post(
        f"/v1/orgs/{tenant['slug']}/tokens",
        headers=_auth(tenant["token"]),
        json={"name": "claude code", "kind": "mcp", "scopes": scopes},
    )
    assert created.status_code == 201, created.text
    return str(created.json()["secret"])


def _rpc(
    client: TestClient, token: str, method: str, params: dict[str, Any] | None = None, **headers: str
) -> Any:
    response = client.post(
        "/v1/mcp",
        headers=_auth(token, **headers),
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _call(client: TestClient, token: str, tool: str, **arguments: Any) -> Any:
    return _rpc(
        client,
        token,
        "tools/call",
        {"name": tool, "arguments": arguments},
        **{"X-Octopoda-Client": "claude-code"},
    )


def _count(sql: str, **params: Any) -> int:
    async def run() -> int:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                return int((await conn.execute(sa.text(sql), params)).scalar_one())
        finally:
            await engine.dispose()

    return asyncio.run(run())


BUCKET = {
    "op": "component.add",
    "component": {
        "tempId": "b",
        "handle": "invoices",
        "kind": "aws_s3_bucket",
        "overrides": {"bucket": "invoices"},
    },
}


def test_protocol_handshake_manifest_and_transport(client: TestClient) -> None:
    tenant = _tenant(client)
    init = _rpc(
        client, tenant["token"], "initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "x"}}
    )
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["name"] == "octopoda" and "tools" in init["result"]["capabilities"]
    note = client.post(
        "/v1/mcp",
        headers=_auth(tenant["token"]),
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert note.status_code == 202
    assert _rpc(client, tenant["token"], "ping")["result"] == {}
    tools = {tool["name"]: tool for tool in _rpc(client, tenant["token"], "tools/list")["result"]["tools"]}
    assert "propose_changes" in tools and not any("apply" in name for name in tools)
    assert tools["propose_changes"]["annotations"]["readOnlyHint"] is False
    assert tools["get_architecture"]["inputSchema"]["required"] == ["architectureId"]
    assert _rpc(client, tenant["token"], "resources/list")["error"]["code"] == -32601
    batch = client.post(
        "/v1/mcp",
        headers=_auth(tenant["token"]),
        json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}],
    )
    assert [reply["id"] for reply in batch.json()] == [1, 2]
    assert client.post("/v1/mcp", headers=_auth(tenant["token"]), content=b"{nope").status_code == 400
    assert client.get("/v1/mcp").status_code == 405
    assert client.post("/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    manifest = client.get("/v1/mcp/tools", headers=_auth(tenant["token"])).json()
    assert manifest["endpoint"] == "/v1/mcp" and len(manifest["tools"]) == len(tools)


def test_read_validate_propose_and_never_apply(client: TestClient) -> None:
    tenant = _tenant(client)
    token = _api_token(client, tenant, ["arch:read", "arch:propose", "evidence:read"])

    graph = _call(client, token, "get_architecture", architectureId=tenant["arc"])["result"]
    assert graph["isError"] is False and graph["structuredContent"]["revision"] == 0
    assert "architecture orders-api" in graph["structuredContent"]["octo"]

    valid = _call(client, token, "validate_changes", architectureId=tenant["arc"], ops=[BUCKET])["result"]
    assert valid["structuredContent"]["ok"] is True

    created = _call(
        client,
        token,
        "propose_changes",
        architectureId=tenant["arc"],
        title="Add invoices",
        ops=[BUCKET],
        baseRevision=0,
    )["result"]
    assert created["isError"] is False, created
    proposal_id = created["structuredContent"]["proposalId"]
    proposals = client.get(
        f"/v1/architectures/{tenant['arc']}/proposals", headers=_auth(tenant["token"])
    ).json()
    proposal = proposals["data"][0]
    assert proposal["status"] == "open" and proposal["createdBy"]["type"] == "agent"
    assert proposal["createdBy"]["client"] == "claude-code"
    assert (
        client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=_auth(tenant["token"])).json()[
            "revision"
        ]
        == 0
    )
    assert proposal_id

    denied = _call(client, token, "apply_changes", architectureId=tenant["arc"], ops=[BUCKET])["result"]
    assert (
        denied["isError"] is True
        and denied["structuredContent"]["error"]["code"] == "OCTO_AGENT_403_TOOL_DENIED"
    )
    assert (
        _count("SELECT count(*) FROM agents.tool_calls WHERE tool = 'apply_changes' AND status = 'denied'")
        >= 1
    )
    assert (
        _count(
            "SELECT count(*) FROM audit.events WHERE action = 'mcp.tool_call' "
            "AND org_id = (SELECT id FROM identity.organizations WHERE slug = :slug)",
            slug=tenant["slug"],
        )
        == 4
    )
    proof = _call(client, token, "request_proof", architectureId=tenant["arc"])
    assert proof["error"]["code"] == -32001  # token lacks proofs:request
    health = _call(client, token, "get_sync_health", architectureId=tenant["arc"])["result"]
    assert health["isError"] is False and "status" in health["structuredContent"]


def test_scopes_tenancy_and_arguments(client: TestClient) -> None:
    tenant = _tenant(client)
    reader = _api_token(client, tenant, ["arch:read"])
    listed = {tool["name"] for tool in _rpc(client, reader, "tools/list")["result"]["tools"]}
    assert "get_architecture" in listed and "propose_changes" not in listed and "get_findings" not in listed
    forbidden = _call(
        client,
        reader,
        "propose_changes",
        architectureId=tenant["arc"],
        title="x",
        ops=[BUCKET],
        baseRevision=0,
    )
    assert forbidden["error"]["code"] == -32001 and forbidden["error"]["data"]["scope"] == "arch:propose"
    missing = _call(client, reader, "get_architecture")
    assert missing["error"]["code"] == -32602
    other = _tenant(client)
    foreign = _call(client, reader, "get_architecture", architectureId=other["arc"])
    assert foreign["error"]["code"] == -32002
    junk = _call(client, reader, "get_architecture", architectureId="arc_nope")
    assert junk["error"]["code"] == -32002
