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


# --- modern revision (2026-07-28) -------------------------------------------------------------

MODERN = "2026-07-28"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT = "io.modelcontextprotocol/clientInfo"


def _modern(
    client: TestClient,
    token: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    name: str | None = None,
    header_version: str = MODERN,
    body_version: str = MODERN,
    client_name: str = "opencode",
) -> Any:
    meta = {
        META_VERSION: body_version,
        META_CLIENT: {"name": client_name, "version": "1.0.0"},
    }
    headers = _auth(
        token,
        **{
            "MCP-Protocol-Version": header_version,
            "Mcp-Method": method,
        },
    )
    if name is not None:
        headers["Mcp-Name"] = name
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {"_meta": meta, **(params or {})},
    }
    return client.post("/v1/mcp", headers=headers, json=body)


def test_modern_revision_discovery_headers_and_errors(client: TestClient) -> None:
    tenant = _tenant(client)
    token = _api_token(client, tenant, ["arch:read"])

    discover = _modern(client, token, "server/discover")
    assert discover.status_code == 200, discover.text
    result = discover.json()["result"]
    assert result["resultType"] == "complete"
    assert result["supportedVersions"][0] == MODERN and "2025-11-25" in result["supportedVersions"]
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "octopoda"
    assert "list_architectures" in result["instructions"]

    listed = _modern(client, token, "tools/list")
    assert listed.status_code == 200
    listed_result = listed.json()["result"]
    assert listed_result["resultType"] == "complete"
    # MCP 2026-07-28 requires both caching hints on cacheable results (opencode validates them).
    assert listed_result["ttlMs"] == 300_000
    assert listed_result["cacheScope"] == "private"

    called = _modern(
        client,
        token,
        "tools/call",
        {"name": "get_architecture", "arguments": {"architectureId": tenant["arc"]}},
        name="get_architecture",
    )
    assert called.status_code == 200, called.text
    assert called.json()["result"]["isError"] is False

    missing_name = _modern(
        client,
        token,
        "tools/call",
        {"name": "get_architecture", "arguments": {"architectureId": tenant["arc"]}},
    )
    assert missing_name.status_code == 400
    assert missing_name.json()["error"]["code"] == -32020

    mismatch = _modern(client, token, "tools/list", body_version="2025-06-18")
    assert mismatch.status_code == 400
    assert mismatch.json()["error"]["code"] == -32020

    unsupported = _modern(client, token, "tools/list", header_version="1900-01-01")
    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == -32022
    assert MODERN in unsupported.json()["error"]["data"]["supported"]

    unknown = _modern(client, token, "prompts/list")
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == -32601

    metadata_echo = _modern(client, token, "tools/list")
    assert metadata_echo.json()["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["version"] == "0.2.0"


def test_modern_batch_is_rejected(client: TestClient) -> None:
    tenant = _tenant(client)
    headers = _auth(tenant["token"], **{"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/list"})
    response = client.post(
        "/v1/mcp",
        headers=headers,
        json=[{"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}],
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32600


def test_list_architectures_is_scoped_and_project_pinned(client: TestClient) -> None:
    tenant = _tenant(client)
    reader = _api_token(client, tenant, ["arch:read"])

    listed = _call(client, reader, "list_architectures")
    assert listed["result"]["isError"] is False, listed
    organizations = listed["result"]["structuredContent"]["organizations"]
    assert [org["slug"] for org in organizations] == [tenant["slug"]]
    ids = [arc["architectureId"] for org in organizations for arc in org["architectures"]]
    assert ids == [tenant["arc"]]

    other_project = client.post(
        f"/v1/orgs/{tenant['slug']}/projects", headers=_auth(tenant["token"]), json={"name": "Billing"}
    ).json()
    other_arc = client.post(
        f"/v1/projects/{other_project['id']}/architectures",
        headers=_auth(tenant["token"]),
        json={"name": "billing-api", "region": "us-east-1"},
    ).json()

    pinned = client.post(
        f"/v1/orgs/{tenant['slug']}/tokens",
        headers=_auth(tenant["token"]),
        json={
            "name": "pinned",
            "kind": "mcp",
            "scopes": ["arch:read"],
            "projectIds": [tenant["project"]],
        },
    ).json()["secret"]
    pinned_list = _call(client, pinned, "list_architectures")["result"]["structuredContent"]["organizations"]
    pinned_ids = [arc["architectureId"] for org in pinned_list for arc in org["architectures"]]
    assert pinned_ids == [tenant["arc"]]
    assert other_arc["id"] not in pinned_ids

    evidence_only = _api_token(client, tenant, ["evidence:read"])
    denied = _call(client, evidence_only, "list_architectures")
    assert denied["error"]["code"] == -32001 and denied["error"]["data"]["scope"] == "arch:read"

    assert (
        _count(
            "SELECT count(*) FROM audit.events WHERE action = 'mcp.tool_call' "
            "AND subject_id = 'list_architectures' "
            "AND org_id = (SELECT id FROM identity.organizations WHERE slug = :slug)",
            slug=tenant["slug"],
        )
        >= 3
    )


def test_list_architectures_works_for_a_person(client: TestClient) -> None:
    tenant = _tenant(client)
    me = client.get("/v1/me", headers=_auth(tenant["token"])).json()
    member_orgs = {membership["organization"]["id"] for membership in me["memberships"]}

    listed = _call(client, tenant["token"], "list_architectures")
    assert listed["result"]["isError"] is False
    organizations = listed["result"]["structuredContent"]["organizations"]
    assert tenant["slug"] in {org["slug"] for org in organizations}
    assert all(org["organizationId"] in member_orgs for org in organizations)


def test_setup_endpoint_lists_clients_and_the_absolute_endpoint(client: TestClient) -> None:
    tenant = _tenant(client)
    response = client.get("/v1/mcp/setup", headers=_auth(tenant["token"]))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["server"]["name"] == "octopoda"
    assert body["transport"] == "streamable-http"
    assert body["endpointUrl"].startswith("http") and body["endpointUrl"].endswith("/v1/mcp")
    assert body["authModes"] == ["bearer"]
    assert body["defaultScopes"] == ["arch:read", "arch:propose", "evidence:read"]
    assert {scope["value"] for scope in body["scopes"]} == {
        "arch:read",
        "arch:propose",
        "evidence:read",
        "proofs:request",
    }
    clients = {client["key"]: client for client in body["clients"]}
    assert {
        "claude-code",
        "cursor",
        "vscode",
        "opencode",
        "codex",
        "claude-web",
        "inspector",
        "curl",
    } <= set(clients)
    assert "{endpoint}" in clients["claude-code"]["snippets"][0]["code"]
    assert "{token}" in clients["claude-code"]["snippets"][0]["code"]
    assert clients["claude-code"]["docsPath"] == "docs/mcp/claude-code.md"
    assert clients["claude-code"]["notes"]

    listed = client.get("/v1/mcp/tools", headers=_auth(tenant["token"])).json()["tools"]
    assert "list_architectures" in {tool["name"] for tool in listed}
    assert client.get("/v1/mcp/setup").status_code == 401


def test_propose_changes_retry_returns_the_same_proposal(client: TestClient) -> None:
    tenant = _tenant(client)
    token = _api_token(client, tenant, ["arch:read", "arch:propose"])
    arguments = {
        "architectureId": tenant["arc"],
        "title": "Retry dedupe",
        "ops": [BUCKET],
        "baseRevision": 0,
    }
    first = _call(client, token, "propose_changes", **arguments)["result"]
    second = _call(client, token, "propose_changes", **arguments)["result"]
    assert first["isError"] is False and second["isError"] is False
    assert first["structuredContent"]["proposalId"] == second["structuredContent"]["proposalId"]
    assert second["_meta"].get("replayed") is True

    proposals = client.get(
        f"/v1/architectures/{tenant['arc']}/proposals", headers=_auth(tenant["token"])
    ).json()["data"]
    assert [proposal["title"] for proposal in proposals].count("Retry dedupe") == 1


def test_token_tool_switches_hide_and_refuse_a_tool(client: TestClient) -> None:
    tenant = _tenant(client)
    created = client.post(
        f"/v1/orgs/{tenant['slug']}/tokens",
        headers=_auth(tenant["token"]),
        json={
            "name": "switched",
            "kind": "mcp",
            "scopes": ["arch:read", "arch:propose"],
            "disabledTools": ["propose_changes"],
        },
    )
    assert created.status_code == 201, created.text
    token = created.json()
    assert token["disabledTools"] == ["propose_changes"]

    names = {tool["name"] for tool in _rpc(client, token["secret"], "tools/list")["result"]["tools"]}
    assert "propose_changes" not in names and "get_architecture" in names

    denied = _call(
        client,
        token["secret"],
        "propose_changes",
        architectureId=tenant["arc"],
        title="x",
        ops=[BUCKET],
        baseRevision=0,
    )
    assert denied["error"]["code"] == -32003
