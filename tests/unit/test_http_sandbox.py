"""HttpSandbox: the backend side of the execution node's HTTP scan API."""

from __future__ import annotations

import httpx
import pytest

from app.modules.evidence.infrastructure.sandbox.http import HttpSandbox
from app.modules.evidence.ports.outbound import SandboxCommand, ScanPlan

TOKEN = "test-scan-token"  # noqa: S105 - test fixture, not a credential


def plan() -> ScanPlan:
    return ScanPlan(
        run_id="run_1",
        workspace_id="ws_00000000000000000000000000",
        org_id="org_1",
        architecture_id="arc_1",
        project_id="prj_1",
        version_id="ver_1",
        graph_revision=3,
        observed_at="2026-12-02T00:00:00Z",
        sandbox_backend="http",
        files={"main.tf": 'resource "aws_s3_bucket" "b" {}'},
        commands=(
            SandboxCommand(id="fmt", argv=("tofu", "fmt", "-check"), timeout_seconds=120),
            SandboxCommand(id="checkov", argv=("checkov", "-d", "."), timeout_seconds=300),
        ),
        addresses={"aws_s3_bucket.b": "cmp_b"},
        source_addresses={},
    )


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_posts_the_plan_and_maps_the_result() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = request.read().decode()
        return httpx.Response(
            200,
            json={
                "run_id": "run_1",
                "workspace_id": "ws_1",
                "node_id": "exec-node-1",
                "commands": [
                    {
                        "id": "fmt",
                        "exit_code": 0,
                        "stdout": "",
                        "stderr": "",
                        "timed_out": False,
                        "duration_ms": 12,
                    },
                    {
                        "id": "checkov",
                        "exit_code": 1,
                        "stdout": "{}",
                        "stderr": "findings",
                        "timed_out": False,
                        "duration_ms": 900,
                    },
                ],
                "error": None,
            },
        )

    sandbox = HttpSandbox(url="http://node.example/exec/v1/scans", token=TOKEN, client=client(handler))
    result = await sandbox.run(plan())

    assert seen["path"] == "/exec/v1/scans"
    assert seen["auth"] == f"Bearer {TOKEN}"
    assert '"image_key":"scanner"' in seen["body"]
    assert '"workspace_id":"ws_00000000000000000000000000"' in seen["body"]
    assert '"files":{"main.tf"' in seen["body"]
    assert result.error is None
    assert result.workspace_id == "ws_1"
    assert result.node_id == "exec-node-1"
    assert [(c.id, c.exit_code) for c in result.commands] == [("fmt", 0), ("checkov", 1)]
    assert result.command("checkov").stdout == "{}"  # type: ignore[union-attr]


async def test_a_rejected_token_is_a_visible_error() -> None:
    sandbox = HttpSandbox(
        url="http://node.example/exec/v1/scans",
        token=TOKEN + "-wrong",
        client=client(lambda _: httpx.Response(401, json={"error": "no"})),
    )
    result = await sandbox.run(plan())
    assert result.commands == ()
    assert "rejected the service token" in (result.error or "")


async def test_an_unreachable_node_is_a_visible_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    sandbox = HttpSandbox(url="http://node.example/exec/v1/scans", token=TOKEN, client=client(handler))
    result = await sandbox.run(plan())
    assert "unreachable" in (result.error or "")


async def test_a_server_error_keeps_the_body_error() -> None:
    sandbox = HttpSandbox(
        url="http://node.example/exec/v1/scans",
        token=TOKEN,
        client=client(lambda _: httpx.Response(502, json={"error": "provision: gvisor failed"})),
    )
    result = await sandbox.run(plan())
    assert result.commands == ()
    assert result.error == "provision: gvisor failed"


@pytest.mark.parametrize("status", [400, 429])
async def test_client_errors_without_a_body_error_get_one(status: int) -> None:
    sandbox = HttpSandbox(
        url="http://node.example/exec/v1/scans",
        token=TOKEN,
        client=client(lambda _: httpx.Response(status, json={"commands": []})),
    )
    result = await sandbox.run(plan())
    assert f"HTTP {status}" in (result.error or "")
