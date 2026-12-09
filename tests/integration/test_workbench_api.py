"""Architecture sandboxes over the real API and Postgres: open one, find it, Load Terraform.

Temporal is replaced by a fake orchestrator (the lifecycle and the node are covered by the workflow
tests); everything else is real, including rendering the committed version to HCL.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import deps
from app.core.config import get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app
from tests.integration.test_evidence_api import SETTINGS, _auth, _database_ready

pytestmark = pytest.mark.skipif(not _database_ready(), reason="database not available")


class FakeOrchestrator:
    started: ClassVar[list[str]] = []
    written: ClassVar[list[dict[str, str]]] = []

    def __init__(self, *_: Any) -> None:
        pass

    async def start_lifecycle(self, workspace: Any, *, workspace_public_id: str, ttl_seconds: int) -> str:
        FakeOrchestrator.started.append(workspace_public_id)
        return workspace.workflow_id

    async def signal(self, workflow_id: str, signal: Any) -> None:
        return None

    async def engine_connected(self) -> bool:
        return True

    async def write_files(self, workflow_id: str, files: dict[str, str]) -> dict[str, Any]:
        FakeOrchestrator.written.append(files)
        return {"files_written": len(files), "bytes_written": sum(len(c) for c in files.values())}


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    patch = pytest.MonkeyPatch()
    patch.setattr(deps, "TemporalWorkspaceOrchestrator", FakeOrchestrator)
    patch.setattr(deps, "get_temporal_client", object)
    with TestClient(create_app(SETTINGS)) as test_client:
        yield test_client
    patch.undo()


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE 'wbn-%'"
        users = "SELECT id FROM identity.users WHERE email LIKE 'dev+wbn%@octopoda.local'"
        tables = (
            "execution.terminal_tickets",
            "execution.workspaces",
            "versions.version_evidence",
            "versions.versions",
            "warehouse.provenance",
            "warehouse.revisions",
            "warehouse.change_sets",
            "warehouse.component_revisions",
            "warehouse.components",
            "warehouse.graph_heads",
            "core.outbox_events",
            "audit.events",
            "core.idempotency_keys",
            "projects.architectures",
            "projects.projects",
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


def _tenant(client: TestClient) -> dict[str, Any]:
    email = f"dev+wbn{uuid.uuid4().hex[:8]}@octopoda.local"
    token = str(client.post("/v1/auth/dev-token", json={"email": email}).json()["accessToken"])
    suffix = uuid.uuid4().hex[:10]
    org = client.post("/v1/orgs", headers=_auth(token), json={"name": f"W {suffix}", "slug": f"wbn-{suffix}"})
    assert org.status_code == 201, org.text
    slug = org.json()["organization"]["slug"]
    project = client.post(f"/v1/orgs/{slug}/projects", headers=_auth(token), json={"name": "Orders"}).json()
    other = client.post(f"/v1/orgs/{slug}/projects", headers=_auth(token), json={"name": "Other"}).json()
    arc = client.post(
        f"/v1/projects/{project['id']}/architectures",
        headers=_auth(token),
        json={"name": "Orders API", "region": "us-east-1"},
    ).json()["id"]
    bucket = {
        "baseRevision": 0,
        "source": {"component": "canvas"},
        "ops": [
            {
                "op": "component.add",
                "component": {
                    "tempId": "b",
                    "handle": "invoices",
                    "kind": "aws_s3_bucket",
                    "overrides": {"bucket": "invoices"},
                },
            }
        ],
    }
    applied = client.post(
        f"/v1/architectures/{arc}/change-sets",
        headers={**_auth(token), "Idempotency-Key": uuid.uuid4().hex},
        json=bucket,
    )
    assert applied.status_code == 200, applied.text
    version = client.get(f"/v1/architectures/{arc}/versions", headers=_auth(token)).json()["data"][0]["id"]
    return {"token": token, "project": project["id"], "other": other["id"], "arc": arc, "version": version}


def _make_ready(workspace_id: str) -> None:
    async def update() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.text(
                        "UPDATE execution.workspaces SET status = 'ready', container_id = 'octo-test', "
                        "node_id = 'exec-node-1' WHERE id = :id"
                    ),
                    {"id": decode(workspace_id, IdPrefix.WORKSPACE)},
                )
        finally:
            await engine.dispose()

    asyncio.run(update())


def test_open_find_and_load_terraform(client: TestClient) -> None:
    t = _tenant(client)
    headers = _auth(t["token"])

    missing = client.get(f"/v1/architectures/{t['arc']}/workspace", headers=headers)
    assert missing.status_code == 404, missing.text

    created = client.post(
        f"/v1/projects/{t['project']}/workspaces",
        headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
        json={"image": "workbench", "architecture": t["arc"]},
    )
    assert created.status_code == 202, created.text
    workspace = created.json()
    assert workspace["image"] == "workbench" and workspace["architectureId"] == t["arc"]
    assert workspace["id"] in FakeOrchestrator.started

    found = client.get(f"/v1/architectures/{t['arc']}/workspace", headers=headers)
    assert found.status_code == 200 and found.json()["id"] == workspace["id"]

    files_url = f"/v1/workspaces/{workspace['id']}/files"
    not_ready = client.post(files_url, headers=headers, json={"version": t["version"]})
    assert not_ready.status_code == 409, not_ready.text

    _make_ready(workspace["id"])
    loaded = client.post(files_url, headers=headers, json={"version": t["version"]})
    assert loaded.status_code == 200, loaded.text
    body = loaded.json()
    assert body["path"] == "/workspace/orders-api" and body["source"] == "version 1"
    files = FakeOrchestrator.written[-1]
    assert "orders-api/README.octopoda" in files
    hcl = "\n".join(content for path, content in files.items() if path.endswith(".tf"))
    assert 'resource "aws_s3_bucket" "invoices"' in hcl
    assert 'source  = "hashicorp/aws"' in hcl

    head = client.post(files_url, headers=headers, json={})
    assert head.status_code == 200 and head.json()["source"] == "the live head"

    both = client.post(files_url, headers=headers, json={"version": t["version"], "proposal": "prp_x"})
    assert both.status_code == 422


def test_architecture_must_belong_to_the_project_and_the_org(client: TestClient) -> None:
    t = _tenant(client)
    wrong_project = client.post(
        f"/v1/projects/{t['other']}/workspaces",
        headers={**_auth(t["token"]), "Idempotency-Key": uuid.uuid4().hex},
        json={"image": "workbench", "architecture": t["arc"]},
    )
    assert wrong_project.status_code == 422, wrong_project.text

    stranger = _tenant(client)
    hidden = client.get(f"/v1/architectures/{t['arc']}/workspace", headers=_auth(stranger["token"]))
    assert hidden.status_code == 404
