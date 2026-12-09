"""Agents end to end on the mock runtime against a real Postgres.

request → planner (A1) → architect (A3: .octo patch → compile → validate) → reviewer (A6) → one
proposal → a person accepts → version → scan (fake sandbox) → security (A4) fix proposal → cost
(A5) saving with a delta → reliability advisor (A8) → chat (A2) answers with sources. Every tool
call is recorded and every step streams an ``agent.*`` outbox event.
"""

import asyncio
import json
import tempfile
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import build_scan_pipeline, get_run_runner
from app.core.config import get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app
from app.modules.cost.application.rate_cards import load_rate_cards
from app.modules.cost.application.services import CostService
from app.modules.cost.infrastructure.repositories import SqlSkuRepository
from app.modules.evidence.application.runner import RunRunner
from app.modules.evidence.ports.outbound import CommandResult, SandboxResult

#: address type → (rule, severity): a finding for every resource of that type in the plan.
RULES = {
    "aws_sqs_queue": ("CKV_AWS_27", "MEDIUM"),
    "aws_s3_bucket": ("CKV_AWS_145", "HIGH"),
    "aws_lambda_function": ("CKV_AWS_50", "LOW"),
}


def _type(address: str) -> str:
    """`module.data.aws_s3_bucket.x` (module tree) or `aws_s3_bucket.x` → `aws_s3_bucket`."""
    return next((part for part in address.split(".") if part.startswith("aws_")), "")


class FakeSandbox:
    """Checkov findings derived from the rendered addresses, so they map onto real components."""

    async def run(self, plan: Any) -> SandboxResult:
        checks = [
            {
                "check_id": RULES[_type(address)][0],
                "check_name": f"Rule for {address}",
                "severity": RULES[_type(address)][1],
                "resource": address,
                "file_path": "main.tf",
                "file_line_range": [1, 5],
                "check_type": "terraform",
            }
            for address in plan.addresses
            if _type(address) in RULES
        ]
        return SandboxResult(
            commands=(
                CommandResult("fmt", 0, "", "", False, 1),
                CommandResult("iac_version", 0, "OpenTofu v1.9.0\n", "", False, 1),
                CommandResult("checkov_version", 0, "3.2.100\n", "", False, 1),
                CommandResult("checkov", 1, "", "", False, 1),
                CommandResult(
                    "checkov_filter", 0, json.dumps({"results": {"failed_checks": checks}}), "", False, 1
                ),
                CommandResult("trivy", 0, '{"Results": []}', "", False, 1),
                CommandResult("tflint", 0, '{"issues": []}', "", False, 1),
            ),
            workspace_id=None,
        )


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT agent FROM agents.runs LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="agents schema (0010) not available")

SETTINGS = get_settings().model_copy(
    update={
        "evidence_temporal_enabled": False,
        "evidence_sandbox_backend": "local",
        "realtime_enabled": False,
        "artifacts_dir": tempfile.mkdtemp(prefix="agents-artifacts-"),
        "r2_endpoint_url": None,
        "r2_access_key_id": None,
        "r2_secret_access_key": None,
        "s3_endpoint_url": None,
        "agents_runtime": "mock",
    }
)


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    async def seed() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with async_sessionmaker(engine)() as session, session.begin():
                await CostService(SqlSkuRepository(session)).sync_rate_cards(load_rate_cards())
        finally:
            await engine.dispose()

    asyncio.run(seed())
    app = create_app(SETTINGS)
    app.dependency_overrides[get_run_runner] = lambda: RunRunner(
        pipeline=lambda session: build_scan_pipeline(session, SETTINGS), sandbox=FakeSandbox()
    )
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="module", autouse=True)
def _purge() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE 'agt-%'"
        users = "SELECT id FROM identity.users WHERE email LIKE 'dev+agt%@octopoda.local'"
        tables = (
            "terraform.plans",
            "agents.tool_calls",
            "agents.messages",
            "agents.runs",
            "agents.sessions",
            "evidence.version_watch",
            "evidence.scan_policies",
            "evidence.cost_lines",
            "evidence.cost_estimates",
            "evidence.evidence_targets",
            "evidence.findings",
            "evidence.evidence",
            "evidence.run_steps",
            "evidence.runs",
            "versions.version_evidence",
            "versions.versions",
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


# --- helpers ---------------------------------------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _tenant(client: TestClient) -> dict[str, Any]:
    email = f"dev+agt{uuid.uuid4().hex[:8]}@octopoda.local"
    token = client.post("/v1/auth/dev-token", json={"email": email}).json()["accessToken"]
    suffix = uuid.uuid4().hex[:10]
    org = client.post(
        "/v1/orgs", headers=_auth(token), json={"name": f"Agents {suffix}", "slug": f"agt-{suffix}"}
    )
    assert org.status_code == 201, org.text
    slug = org.json()["organization"]["slug"]
    project = client.post(f"/v1/orgs/{slug}/projects", headers=_auth(token), json={"name": "Orders"}).json()
    architecture = client.post(
        f"/v1/projects/{project['id']}/architectures",
        headers=_auth(token),
        json={"name": "orders-api", "region": "us-east-1"},
    ).json()
    return {"token": token, "project": project["id"], "arc": architecture["id"], "slug": slug}


def _session(client: TestClient, tenant: dict[str, Any]) -> str:
    created = client.post(
        f"/v1/projects/{tenant['project']}/agent/sessions",
        headers=_auth(tenant["token"]),
        json={"architectureId": tenant["arc"], "title": "e2e"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["streamChannel"] == f"arch:{tenant['arc']}"
    return str(created.json()["id"])


def _ask(
    client: TestClient,
    tenant: dict[str, Any],
    session: str,
    text: str,
    *,
    agent: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    response = client.post(
        f"/v1/agent/sessions/{session}/messages",
        headers={**_auth(tenant["token"]), "Idempotency-Key": key or uuid.uuid4().hex},
        json={"text": text, **({"agent": agent} if agent else {})},
    )
    assert response.status_code == 202, response.text
    return _wait(client, tenant, response.json()["run"]["id"])


def _wait(client: TestClient, tenant: dict[str, Any], run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        body = client.get(f"/v1/agent/runs/{run_id}", headers=_auth(tenant["token"])).json()
        if body["status"] != "running":
            return dict(body)
        time.sleep(0.05)
    raise AssertionError(f"agent run {run_id} never finished")


def _accept(client: TestClient, tenant: dict[str, Any], proposal: str) -> None:
    accepted = client.post(f"/v1/proposals/{proposal}/accept", headers=_auth(tenant["token"]))
    assert accepted.status_code == 200, accepted.text


def _scan_latest(client: TestClient, tenant: dict[str, Any]) -> None:
    versions = client.get(
        f"/v1/architectures/{tenant['arc']}/versions", headers=_auth(tenant["token"])
    ).json()
    version = versions["data"][0]["id"]
    started = client.post(
        f"/v1/architectures/{tenant['arc']}/versions/{version}/runs",
        headers={**_auth(tenant["token"]), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert started.status_code == 202, started.text
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        run = client.get(f"/v1/runs/{started.json()['id']}", headers=_auth(tenant["token"])).json()
        if run["status"] not in {"queued", "running"}:
            assert run["status"] == "passed", run
            return
        time.sleep(0.05)
    raise AssertionError("scan never finished")


def _handles(client: TestClient, tenant: dict[str, Any]) -> dict[str, dict[str, Any]]:
    graph = client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=_auth(tenant["token"])).json()
    return {component["handle"]: component for component in graph["components"]}


def _events(session: str) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        sa.text(
                            "SELECT event_type, payload FROM core.outbox_events WHERE aggregate_id = :s "
                            "ORDER BY occurred_at, id"
                        ),
                        {"s": decode(session, IdPrefix.SESSION)},
                    )
                ).all()
                return [{"type": row[0], **row[1]} for row in rows]
        finally:
            await engine.dispose()

    return asyncio.run(run())


# --- tests -----------------------------------------------------------------------------------


def test_catalog_lists_the_agents_and_has_no_apply_tool(client: TestClient) -> None:
    tenant = _tenant(client)
    catalog = client.get("/v1/agents", headers=_auth(tenant["token"])).json()
    assert catalog["runtime"] == "mock"
    assert [agent["code"] for agent in catalog["agents"]] == [
        "A1",
        "A2",
        "A3",
        "A4",
        "A5",
        "A6",
        "A6+",  # assess (git onboarding): report only, no writes
        "A7",
        "A8",
        "A9",
        "A10",
    ]
    tools = {tool["name"]: tool for tool in catalog["tools"]}
    # The only writes: a proposal (a person accepts it) and a draft generation plan (a person approves it).
    assert [name for name, tool in tools.items() if tool["writes"]] == [
        "propose_changes",
        "save_terraform_plan",
    ]
    assert not any("apply" in name or "delete" in name for name in tools)
    assert "agent.proposal" in catalog["streamEvents"]


def test_full_lifecycle_request_to_accepted_versions(client: TestClient) -> None:  # noqa: PLR0915 - one scenario
    tenant = _tenant(client)
    session = _session(client, tenant)

    # A2 → A1 → A3 → A6: chat hands the change request to the planner; one proposal comes back
    built = _ask(
        client,
        tenant,
        session,
        "Add a lambda function for orders that consumes an SQS queue with a dead letter queue "
        "and stores invoices in an S3 bucket",
    )
    assert built["status"] == "succeeded", built
    assert built["proposalId"], built
    report = built["report"]
    assert report["plan"][0] == "iac" and report["review"]["ok"] is True
    tools = [call["tool"] for call in built["toolCalls"]]
    for expected in ("get_architecture", "parse_dsl", "compile_dsl", "validate_changes", "propose_changes"):
        assert expected in tools, tools
    assert all(call["policyDecision"] == "allow" for call in built["toolCalls"])

    events = _events(session)
    types = [event["type"] for event in events]
    for expected in ("agent.node", "agent.token", "agent.tool_call", "agent.tool_result", "agent.proposal"):
        assert expected in types, types
    assert types[-1] == "agent.done" and events[-1]["status"] == "succeeded"
    assert [event["seq"] for event in events] == sorted(event["seq"] for event in events)
    assert any(e["type"] == "agent.node" and e["node"] == "handoff" for e in events)

    proposal = client.get(f"/v1/proposals/{built['proposalId']}", headers=_auth(tenant["token"])).json()
    assert proposal["status"] == "open" and proposal["createdBy"]["type"] == "agent"
    _accept(client, tenant, built["proposalId"])  # a person decides
    handles = _handles(client, tenant)
    for handle in ("orders-fn", "orders-queue", "orders-queue-dlq", "orders-bucket", "orders-vpc"):
        assert handle in handles, sorted(handles)
    assert handles["orders-fn"]["parentId"] == handles["orders-private-a"]["id"]

    # evidence on the new version, then A4 proposes fixes for the rules it knows
    _scan_latest(client, tenant)
    secured = _ask(client, tenant, session, "Review the security findings and fix them", agent="security")
    assert secured["status"] == "succeeded" and secured["proposalId"], secured
    assert set(secured["report"]["agents"]["security"]["fixedRules"]) >= {"CKV_AWS_27", "CKV_AWS_145"}
    _accept(client, tenant, secured["proposalId"])
    handles = _handles(client, tenant)
    assert handles["orders-queue"]["overrides"]["sqs_managed_sse_enabled"] is True
    encryption = handles["orders-bucket"]["overrides"]["server_side_encryption_configuration"]
    assert (
        encryption[0]["rule"][0]["apply_server_side_encryption_by_default"][0]["sse_algorithm"] == "aws:kms"
    )
    assert handles["orders-fn"]["overrides"]["tracing_config"] == [{"mode": "Active"}]
    assert secured["report"]["review"]["dropped"] == []

    # A5: Graviton saving with the delta priced by the in-house cost engine
    cheaper = _ask(client, tenant, session, "How can we reduce cost?", agent="cost")
    assert cheaper["status"] == "succeeded" and cheaper["proposalId"], cheaper
    assert any("Graviton" in note for note in cheaper["report"]["notes"])
    assert cheaper["report"]["cost"]["deltaCents"] <= 0
    _accept(client, tenant, cheaper["proposalId"])
    assert _handles(client, tenant)["orders-fn"]["overrides"]["architectures"] == ["arm64"]

    # A8: nothing to fix (the DLQ exists), advice only for the single-subnet VPC
    advised = _ask(client, tenant, session, "Check reliability", agent="advisor")
    assert advised["status"] == "succeeded" and advised["proposalId"] is None
    assert any("single subnet" in item for item in advised["report"]["advice"])

    # A2 answers a question with sources and no proposal
    answered = _ask(client, tenant, session, "What does my architecture cost and is it secure?")
    assert answered["status"] == "succeeded" and answered["proposalId"] is None
    detail = client.get(f"/v1/agent/sessions/{session}", headers=_auth(tenant["token"])).json()
    last = detail["messages"][-1]
    assert last["role"] == "assistant" and "components at revision" in last["text"]
    assert last["sources"], last
    assert [m["role"] for m in detail["messages"]].count("user") == 5
    versions = client.get(
        f"/v1/architectures/{tenant['arc']}/versions", headers=_auth(tenant["token"])
    ).json()
    assert len(versions["data"]) == 3  # build, security fix, cost saving — each accepted by a person

    # the version-range PR comment closes the loop
    comment = client.get(
        f"/v1/architectures/{tenant['arc']}/pr-comment?from=1&to=3", headers=_auth(tenant["token"])
    )
    assert comment.status_code == 200, comment.text


def test_list_sessions_is_architecture_scoped_and_paginated(client: TestClient) -> None:
    tenant = _tenant(client)
    first = _session(client, tenant)
    second = _session(client, tenant)

    other_arc = client.post(
        f"/v1/projects/{tenant['project']}/architectures",
        headers=_auth(tenant["token"]),
        json={"name": "another-api", "region": "us-east-1"},
    ).json()
    other_session = client.post(
        f"/v1/projects/{tenant['project']}/agent/sessions",
        headers=_auth(tenant["token"]),
        json={"architectureId": other_arc["id"], "title": "other architecture"},
    )
    assert other_session.status_code == 201, other_session.text

    page = client.get(f"/v1/architectures/{tenant['arc']}/agent/sessions", headers=_auth(tenant["token"]))
    assert page.status_code == 200, page.text
    body = page.json()
    assert [row["id"] for row in body["data"]] == [second, first]
    assert all(row["architectureId"] == tenant["arc"] for row in body["data"])
    assert other_session.json()["id"] not in {row["id"] for row in body["data"]}

    first_page = client.get(
        f"/v1/architectures/{tenant['arc']}/agent/sessions",
        headers=_auth(tenant["token"]),
        params={"limit": 1},
    ).json()
    assert [row["id"] for row in first_page["data"]] == [second]
    assert first_page["nextCursor"]
    second_page = client.get(
        f"/v1/architectures/{tenant['arc']}/agent/sessions",
        headers=_auth(tenant["token"]),
        params={"limit": 1, "cursor": first_page["nextCursor"]},
    ).json()
    assert [row["id"] for row in second_page["data"]] == [first]
    assert second_page["nextCursor"] is None

    bad_cursor = client.get(
        f"/v1/architectures/{tenant['arc']}/agent/sessions",
        headers=_auth(tenant["token"]),
        params={"cursor": "not-a-cursor"},
    )
    assert bad_cursor.status_code == 422
    assert bad_cursor.json()["error"]["code"] == "OCTO_AGENT_422_CURSOR"

    other = _tenant(client)
    hidden = client.get(f"/v1/architectures/{tenant['arc']}/agent/sessions", headers=_auth(other["token"]))
    assert hidden.status_code == 404


def test_idempotency_busy_session_cancel_and_tenancy(client: TestClient) -> None:
    tenant = _tenant(client)
    session = _session(client, tenant)
    key = uuid.uuid4().hex
    first = _ask(client, tenant, session, "Add a queue for payments", agent="iac", key=key)
    replay = client.post(
        f"/v1/agent/sessions/{session}/messages",
        headers={**_auth(tenant["token"]), "Idempotency-Key": key},
        json={"text": "Add a queue for payments", "agent": "iac"},
    )
    assert replay.status_code == 202 and replay.json()["run"]["id"] == first["id"]
    conflict = client.post(
        f"/v1/agent/sessions/{session}/messages",
        headers={**_auth(tenant["token"]), "Idempotency-Key": key},
        json={"text": "something else"},
    )
    assert conflict.status_code == 409

    bad = client.post(
        f"/v1/agent/sessions/{session}/messages",
        headers={**_auth(tenant["token"]), "Idempotency-Key": uuid.uuid4().hex},
        json={"text": "hi", "agent": "terraform_apply"},
    )
    assert bad.status_code == 422

    cancelled = client.post(f"/v1/agent/runs/{first['id']}/cancel", headers=_auth(tenant["token"]))
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "succeeded"  # already finished

    other = _tenant(client)
    assert client.get(f"/v1/agent/sessions/{session}", headers=_auth(other["token"])).status_code == 404
    assert client.get(f"/v1/agent/runs/{first['id']}", headers=_auth(other["token"])).status_code == 404
    foreign = client.post(
        f"/v1/projects/{other['project']}/agent/sessions",
        headers=_auth(other["token"]),
        json={"architectureId": tenant["arc"]},
    )
    assert foreign.status_code == 404


class FakeTerminals:
    """Stands in for the evidence ticket signer: records which sandbox was asked for."""

    def __init__(self) -> None:
        self.asked: list[uuid.UUID] = []

    def view_ticket(self, actor: Any, org_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any]:
        self.asked.append(run_id)
        return {
            "ticket": "view-ticket",
            "workspaceId": f"ws_{run_id.hex[:26]}",
            "path": "/exec/v1/scans/ws_x/terminal",
            "url": None,
            "protocol": "octopoda.terminal.v1",
            "expiresAt": "2030-01-01T00:00:00Z",
            "ttlSeconds": 30,
        }


def _record_call(run: str, tool: str, status: str) -> str:
    """A tool call row of an existing run, as the runner writes it (a sandbox check in flight)."""

    async def insert() -> uuid.UUID:
        call_id = uuid.uuid4()
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.text(
                        "INSERT INTO agents.tool_calls (id, org_id, session_id, run_id, actor, tool, args, "
                        "status, policy_decision, created_at) SELECT :id, org_id, session_id, id, "
                        "CAST(:actor AS jsonb), :tool, '{}'::jsonb, :status, 'allow', now() FROM agents.runs "
                        "WHERE id = :run"
                    ),
                    {
                        "id": call_id,
                        "tool": tool,
                        "status": status,
                        "run": decode(run, IdPrefix.AGENT_RUN),
                        "actor": json.dumps({"type": "agent", "id": "octopoda-iac"}),
                    },
                )
        finally:
            await engine.dispose()
        return call_id

    from app.core.ids import encode  # noqa: PLC0415 - local to this helper

    return encode(IdPrefix.TOOL_CALL, asyncio.run(insert()))


def test_a_running_sandbox_check_gets_a_view_ticket(client: TestClient) -> None:
    from app.api.deps import get_agent_sandbox_terminal  # noqa: PLC0415

    terminals = FakeTerminals()
    client.app.dependency_overrides[get_agent_sandbox_terminal] = lambda: terminals  # type: ignore[attr-defined]
    try:
        tenant = _tenant(client)
        run = _ask(client, tenant, _session(client, tenant), "What does this architecture cost?")
        running = _record_call(run["id"], "sandbox_validate", "running")

        def ticket(call: str, token: str = tenant["token"]) -> Any:
            return client.post(
                f"/v1/agent/runs/{run['id']}/tool-calls/{call}/terminal-ticket", headers=_auth(token)
            )

        issued = ticket(running)
        assert issued.status_code == 201, issued.text
        assert issued.json()["ticket"] == "view-ticket"
        assert terminals.asked == [decode(running, IdPrefix.TOOL_CALL)]  # the sandbox is the call's

        assert ticket(_record_call(run["id"], "sandbox_scan", "ok")).status_code == 409  # finished
        assert ticket(_record_call(run["id"], "get_architecture", "running")).status_code == 409  # no sandbox
        assert ticket("tcl_" + "0" * 26).status_code == 404
        assert ticket("nonsense").status_code == 404

        other = _tenant(client)
        assert ticket(running, other["token"]).status_code == 404  # another org never learns it exists
        assert len(terminals.asked) == 1
    finally:
        client.app.dependency_overrides.pop(get_agent_sandbox_terminal, None)  # type: ignore[attr-defined]


def test_the_terraform_planner_drafts_a_plan_people_approve(client: TestClient) -> None:
    tenant = _tenant(client)
    session = _session(client, tenant)
    built = _ask(client, tenant, session, "Add an S3 bucket for invoices", agent="iac")
    assert built["proposalId"], built
    _accept(client, tenant, built["proposalId"])

    planned = _ask(client, tenant, session, "Plan the Terraform", agent="terraform")
    assert planned["status"] == "succeeded", planned
    assert planned["proposalId"] is None
    tools = [call["tool"] for call in planned["toolCalls"]]
    assert tools[:2] == ["terraform_plan_context", "check_terraform_spec"]
    assert tools[-1] == "save_terraform_plan"
    plan_id = planned["report"]["terraformPlan"]["planId"]
    assert plan_id.startswith("tfp_")

    headers = _auth(tenant["token"])
    plans = client.get(f"/v1/architectures/{tenant['arc']}/terraform-plans", headers=headers).json()
    assert plans["latest"]["id"] == plan_id and plans["latest"]["status"] == "draft"
    assert plans["latest"]["createdBy"]["type"] == "agent"
    assert plans["approved"] is None
    approved = client.post(
        f"/v1/architectures/{tenant['arc']}/terraform-plans/{plan_id}/approve", headers=headers
    )
    assert approved.status_code == 200, approved.text
    live = client.get(f"/v1/architectures/{tenant['arc']}/terraform", headers=headers).json()
    assert live["reviewed"] is True and live["planId"] == plan_id
    assert "README.md" in {item["path"] for item in live["files"]}
