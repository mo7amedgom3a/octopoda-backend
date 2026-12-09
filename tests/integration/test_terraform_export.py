"""P6 export against a real Postgres: import → accept → export → zip → download.

The rendered module must be `fmt`-clean (and `validate`-clean when the provider cache exists), the
second export must be byte-identical, and the artifact endpoint must serve the zip.
"""

import asyncio
import io
import os
import time
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings
from app.core.ids import IdPrefix, decode, encode
from app.main import create_app
from app.modules.terraform.domain.entities import TerraformPlan
from app.modules.terraform.domain.generation_spec import TerraformGenerationSpec
from app.modules.terraform.infrastructure.repositories import SqlTerraformPlanRepository
from app.shared.vocabulary import ActorRef, ActorType

PLAN = Path(__file__).resolve().parents[2] / "examples" / "orders-infra" / "plan.json"
PLUGIN_DIR = os.path.expanduser("~/.terraform.d/plugin-cache")


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM terraform.export_jobs LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="terraform schema not available")


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    settings = get_settings().model_copy(
        update={
            "s3_endpoint_url": None,
            "r2_endpoint_url": None,
            "r2_access_key_id": None,
            "r2_secret_access_key": None,
            "artifacts_dir": str(tmp_path_factory.mktemp("artifacts")),
            # fmt-only validation: `init` needs the pinned provider to be installable for this
            # module, which depends on the machine's provider cache. A deployment that has one sets
            # TERRAFORM_PLUGIN_DIR and gets init/validate on top of fmt.
            "terraform_plugin_dir": None,
        }
    )
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture(scope="module")
def tenant(client: TestClient) -> dict[str, Any]:
    email = f"dev+p5{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    slug = f"p5-{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "P5 tenant", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{org['slug']}/projects", headers=headers, json={"name": "Orders"}).json()
    return {"headers": headers, "org": org, "project": project}


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        statements = (
            f"DELETE FROM terraform.file_ownership WHERE org_id IN ({orgs})",
            f"DELETE FROM terraform.export_jobs WHERE org_id IN ({orgs})",
            f"DELETE FROM terraform.plans WHERE org_id IN ({orgs})",
            f"DELETE FROM terraform.import_jobs WHERE org_id IN ({orgs})",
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
            f"DELETE FROM core.idempotency_keys WHERE org_id IN ({orgs})",
            f"DELETE FROM projects.architectures WHERE org_id IN ({orgs})",
            f"DELETE FROM projects.projects WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.api_tokens WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.api_tokens WHERE created_by IN ({users})",
            f"DELETE FROM identity.memberships WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.memberships WHERE user_id IN ({users})",
            f"DELETE FROM identity.organizations WHERE id IN ({orgs})",
            f"DELETE FROM identity.users WHERE id IN ({users})",
        )
        parameters = {"org_pattern": "p5-%", "user_pattern": "dev+p5%@octopoda.local"}
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


# --- helpers ---------------------------------------------------------------------------------


def _version(client: TestClient, tenant: dict[str, Any], arc: str) -> str:
    res = client.get(f"/v1/architectures/{arc}/versions", headers=tenant["headers"])
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data, "the import proposal was not accepted"
    return str(data[0]["id"])


def _imported(client: TestClient, tenant: dict[str, Any]) -> dict[str, Any]:
    """Create an architecture, import the fixture and accept the proposal (version 1)."""
    architecture = client.post(
        f"/v1/projects/{tenant['project']['id']}/architectures",
        headers=tenant["headers"],
        json={"name": f"orders-{uuid.uuid4().hex[:8]}"},
    ).json()
    arc = architecture["id"]
    started = client.post(
        f"/v1/projects/{tenant['project']['id']}/imports",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        data={"architecture": arc},
        files={"file": ("plan.json", PLAN.read_bytes(), "application/json")},
    )
    assert started.status_code == 202, started.text
    job_id = started.json()["id"]
    body: dict[str, Any] = {}
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        body = client.get(f"/v1/imports/{job_id}", headers=tenant["headers"]).json()
        if body["status"] in {"succeeded", "failed", "quarantined"}:
            break
        time.sleep(0.05)
    assert body["status"] == "succeeded", body
    accepted = client.post(f"/v1/proposals/{body['proposalId']}/accept", headers=tenant["headers"])
    assert accepted.status_code == 200, accepted.text
    return {"arc": arc, "version": _version(client, tenant, arc), "import": body}


def _start_export(
    client: TestClient, tenant: dict[str, Any], *, arc: str, version: str, key: str | None = None
) -> Any:
    return client.post(
        f"/v1/architectures/{arc}/versions/{version}/exports",
        headers={**tenant["headers"], "Idempotency-Key": key or uuid.uuid4().hex},
        json={"target": "terraform"},
    )


def _wait_export(
    client: TestClient, tenant: dict[str, Any], export_id: str, *, timeout: float = 60.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = client.get(f"/v1/exports/{export_id}", headers=tenant["headers"]).json()
        if body["status"] in {"succeeded", "failed", "cancelled"}:
            return body
        time.sleep(0.1)
    raise AssertionError(f"export did not finish: {body}")


# --- tests -----------------------------------------------------------------------------------


def test_export_produces_a_validated_zip(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    started = _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"])
    assert started.status_code == 202, started.text
    assert started.json()["id"].startswith("exp_")

    body = _wait_export(client, tenant, started.json()["id"])
    assert body["status"] == "succeeded", body
    assert body["bundleHash"]
    assert all(diagnostic["level"] != "error" for diagnostic in body["diagnostics"])

    artifact = client.get(f"/v1/exports/{started.json()['id']}/artifact", headers=tenant["headers"])
    assert artifact.status_code == 200, artifact.text
    assert artifact.headers["content-type"].startswith("application/zip")
    names = set(zipfile.ZipFile(io.BytesIO(artifact.content)).namelist())
    assert {"versions.tf", "main.tf", "modules/network/main.tf", "modules/compute/main.tf"} <= names


def test_the_export_is_deterministic(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    first = _wait_export(
        client,
        tenant,
        _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"]).json()["id"],
    )
    second = _wait_export(
        client,
        tenant,
        _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"]).json()["id"],
    )

    assert first["bundleHash"] == second["bundleHash"]
    one = client.get(f"/v1/exports/{first['id']}/artifact", headers=tenant["headers"]).content
    two = client.get(f"/v1/exports/{second['id']}/artifact", headers=tenant["headers"]).content
    assert one == two


def test_the_same_idempotency_key_replays(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    key = uuid.uuid4().hex
    first = _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"], key=key)
    assert first.status_code == 202, first.text
    _wait_export(client, tenant, first.json()["id"])

    again = _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"], key=key)
    assert again.status_code == 202, again.text
    assert again.json()["id"] == first.json()["id"]

    other = _start_export(
        client, tenant, arc=fixture["arc"], version=fixture["version"], key=uuid.uuid4().hex
    )
    assert other.status_code == 202, other.text
    assert other.json()["id"] != first.json()["id"]


def test_an_unknown_version_is_404(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    res = _start_export(client, tenant, arc=fixture["arc"], version="ver_01M8M0AAAAAAAAAAAAAAAAAAAAA")
    assert res.status_code == 404, res.text


def test_another_tenant_cannot_read_the_export(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    export_id = _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"]).json()["id"]
    _wait_export(client, tenant, export_id)

    email = f"dev+p5{uuid.uuid4().hex[:8]}@octopoda.local"
    other = client.post("/v1/auth/dev-token", json={"email": email}).json()
    res = client.get(f"/v1/exports/{export_id}", headers={"Authorization": f"Bearer {other['accessToken']}"})
    assert res.status_code == 404


def test_preview_returns_the_module_files(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    res = client.get(
        f"/v1/architectures/{fixture['arc']}/versions/{fixture['version']}/terraform",
        headers=tenant["headers"],
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["versionId"] == fixture["version"]
    assert body["target"] == "terraform" and body["bundleHash"]
    paths = {item["path"] for item in body["files"]}
    assert body["layout"] == "modules"
    assert {"main.tf", "providers.tf", "versions.tf", "modules/network/main.tf"} <= paths
    assert "modules/compute/main.tf" in paths
    assert all(item["language"] == "hcl" and item["content"] for item in body["files"])
    assert isinstance(body["diagnostics"], list)

    flat = client.get(
        f"/v1/architectures/{fixture['arc']}/versions/{fixture['version']}/terraform",
        headers=tenant["headers"],
        params={"layout": "flat"},
    )
    assert flat.status_code == 200, flat.text
    assert {"versions.tf", "vpc.tf", "lambda_function.tf"} <= {item["path"] for item in flat.json()["files"]}


def test_live_terraform_follows_the_head(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    res = client.get(f"/v1/architectures/{fixture['arc']}/terraform", headers=tenant["headers"])
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["versionId"] == fixture["arc"]
    assert body["revision"] >= 1
    paths = {item["path"] for item in body["files"]}
    assert {"main.tf", "modules/compute/main.tf"} <= paths
    # The live head equals the version it just froze.
    version = client.get(
        f"/v1/architectures/{fixture['arc']}/versions/{fixture['version']}/terraform",
        headers=tenant["headers"],
    ).json()
    assert body["bundleHash"] == version["bundleHash"]

    missing = client.get(
        f"/v1/architectures/{fixture['arc']}/terraform",
        headers=tenant["headers"],
        params={"proposal": "prp_00000000000000000000000000"},
    )
    assert missing.status_code == 404


def test_import_and_export_history_are_architecture_scoped(
    client: TestClient, tenant: dict[str, Any]
) -> None:
    fixture = _imported(client, tenant)
    export = _wait_export(
        client,
        tenant,
        _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"]).json()["id"],
    )

    imports = client.get(f"/v1/architectures/{fixture['arc']}/imports", headers=tenant["headers"])
    assert imports.status_code == 200, imports.text
    jobs = imports.json()["data"]
    assert [job["id"] for job in jobs] == [fixture["import"]["id"]]
    assert jobs[0]["proposalId"] == fixture["import"]["proposalId"]
    assert jobs[0]["status"] == "succeeded"

    exports = client.get(f"/v1/architectures/{fixture['arc']}/exports", headers=tenant["headers"])
    assert exports.status_code == 200, exports.text
    assert [row["id"] for row in exports.json()["data"]] == [export["id"]]
    assert exports.json()["data"][0]["versionId"] == fixture["version"]

    second = _wait_export(
        client,
        tenant,
        _start_export(client, tenant, arc=fixture["arc"], version=fixture["version"]).json()["id"],
    )
    first_page = client.get(
        f"/v1/architectures/{fixture['arc']}/exports",
        headers=tenant["headers"],
        params={"limit": 1},
    ).json()
    assert [row["id"] for row in first_page["data"]] == [second["id"]]
    assert first_page["nextCursor"]
    last_page = client.get(
        f"/v1/architectures/{fixture['arc']}/exports",
        headers=tenant["headers"],
        params={"limit": 1, "cursor": first_page["nextCursor"]},
    ).json()
    assert [row["id"] for row in last_page["data"]] == [export["id"]]
    assert last_page["nextCursor"] is None

    second_fixture = _imported(client, tenant)
    assert second_fixture["arc"] != fixture["arc"]
    still = client.get(f"/v1/architectures/{fixture['arc']}/imports", headers=tenant["headers"]).json()
    assert [job["id"] for job in still["data"]] == [fixture["import"]["id"]]

    bad_cursor = client.get(
        f"/v1/architectures/{fixture['arc']}/imports",
        headers=tenant["headers"],
        params={"cursor": "not-a-cursor"},
    )
    assert bad_cursor.status_code == 422
    assert bad_cursor.json()["error"]["code"] == "OCTO_TF_422_CURSOR"

    other = client.post(
        "/v1/auth/dev-token",
        json={"email": f"dev+other{uuid.uuid4().hex[:8]}@octopoda.local"},
    ).json()
    other_headers = {"Authorization": f"Bearer {other['accessToken']}"}
    assert client.get(f"/v1/architectures/{fixture['arc']}/imports", headers=other_headers).status_code == 404
    assert client.get(f"/v1/architectures/{fixture['arc']}/exports", headers=other_headers).status_code == 404


def test_preview_is_tenant_scoped(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    other = client.post(
        "/v1/auth/dev-token",
        json={"email": f"dev+other{uuid.uuid4().hex[:8]}@octopoda.local"},
    ).json()
    res = client.get(
        f"/v1/architectures/{fixture['arc']}/versions/{fixture['version']}/terraform",
        headers={"Authorization": f"Bearer {other['accessToken']}"},
    )
    assert res.status_code == 404


def test_quick_checks_read_the_live_graph(client: TestClient, tenant: dict[str, Any]) -> None:
    fixture = _imported(client, tenant)
    res = client.get(f"/v1/architectures/{fixture['arc']}/checks", headers=tenant["headers"])
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["architectureId"] == fixture["arc"]
    assert body["revision"] >= 1
    assert body["checks"], "the imported orders fixture has findings a quick check sees"
    first = body["checks"][0]
    assert first["componentId"].startswith("cmp_") and first["source"] == "quick"
    assert sum(body["counts"].values()) == len(body["checks"])

    other = client.post(
        "/v1/auth/dev-token", json={"email": f"dev+other{uuid.uuid4().hex[:8]}@octopoda.local"}
    ).json()
    hidden = client.get(
        f"/v1/architectures/{fixture['arc']}/checks",
        headers={"Authorization": f"Bearer {other['accessToken']}"},
    )
    assert hidden.status_code == 404


def _seed_draft(tenant: dict[str, Any], arc: str, spec: dict[str, Any]) -> str:
    """A draft plan as the planner agent would save it (the API has no "create" route)."""
    plan = TerraformPlan(
        org_id=decode(tenant["org"]["id"], IdPrefix.ORGANIZATION),
        architecture_id=decode(arc, IdPrefix.ARCHITECTURE),
        base_revision=1,
        spec=TerraformGenerationSpec.model_validate(spec),
        created_by=ActorRef(type=ActorType.SYSTEM, id="test"),
    )

    async def insert() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                await SqlTerraformPlanRepository(session).insert(plan)
        finally:
            await engine.dispose()

    asyncio.run(insert())
    return encode(IdPrefix.TERRAFORM_PLAN, plan.id)


def test_an_approved_plan_shapes_the_live_view_and_exports(
    client: TestClient, tenant: dict[str, Any]
) -> None:
    fixture = _imported(client, tenant)
    arc = fixture["arc"]
    live = client.get(f"/v1/architectures/{arc}/terraform", headers=tenant["headers"]).json()
    assert live["reviewed"] is False
    assert live["planId"] is None

    plan_id = _seed_draft(
        tenant,
        arc,
        {
            "locals": {"common_tags": {"Project": "orders", "ManagedBy": "terraform"}},
            "readme": "# Orders\n\nReviewed module.",
        },
    )
    listed = client.get(f"/v1/architectures/{arc}/terraform-plans", headers=tenant["headers"])
    assert listed.status_code == 200, listed.text
    assert listed.json()["latest"]["status"] == "draft"
    approved = client.post(
        f"/v1/architectures/{arc}/terraform-plans/{plan_id}/approve", headers=tenant["headers"]
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    reviewed = client.get(f"/v1/architectures/{arc}/terraform", headers=tenant["headers"]).json()
    assert reviewed["reviewed"] is True
    assert reviewed["planId"] == plan_id
    assert reviewed["planStale"] is False
    files = {item["path"]: item["content"] for item in reviewed["files"]}
    assert "README.md" in files
    assert "default_tags" in files["providers.tf"]
    assert reviewed["bundleHash"] != live["bundleHash"]

    started = _start_export(client, tenant, arc=arc, version=fixture["version"])
    assert started.status_code == 202, started.text
    body = _wait_export(client, tenant, started.json()["id"])
    assert body["status"] == "succeeded", body
    assert any(item["code"] == "OCTO_TF_200_PLAN" for item in body["diagnostics"])
    artifact = client.get(f"/v1/exports/{started.json()['id']}/artifact", headers=tenant["headers"])
    assert "README.md" in zipfile.ZipFile(io.BytesIO(artifact.content)).namelist()
