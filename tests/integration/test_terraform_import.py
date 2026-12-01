"""P4 import against a real Postgres: upload → job → proposal → version 2.

Skipped when the migrated database is unavailable. Every org is slugged ``p4-`` and purged.
The fixture is `examples/orders-infra/plan.json` (generated credential-free, committed).
"""

import asyncio
import json
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import create_app

PLAN = Path(__file__).resolve().parents[2] / "examples" / "orders-infra" / "plan.json"


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM terraform.import_jobs LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="terraform schema not available")


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    # No object storage in tests: the in-process runner keeps the sanitized plan in memory.
    settings = get_settings().model_copy(
        update={
            "s3_endpoint_url": None,
            "r2_endpoint_url": None,
            "r2_access_key_id": None,
            "r2_secret_access_key": None,
            "artifacts_dir": str(tmp_path_factory.mktemp("artifacts")),
        }
    )
    with TestClient(create_app(settings)) as c:  # lifespan: engine + relay
        yield c


@pytest.fixture(scope="module")
def tenant(client: TestClient) -> dict[str, Any]:
    email = f"dev+p4{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    slug = f"p4-{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "P4 tenant", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{org['slug']}/projects", headers=headers, json={"name": "Orders"}).json()
    architecture = client.post(
        f"/v1/projects/{project['id']}/architectures", headers=headers, json={"name": "orders-api"}
    ).json()
    return {
        "headers": headers,
        "org": org,
        "project": project,
        "architecture": architecture,
        "arc": architecture["id"],
    }


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        statements = (
            f"DELETE FROM terraform.file_ownership WHERE org_id IN ({orgs})",
            f"DELETE FROM terraform.export_jobs WHERE org_id IN ({orgs})",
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
            f"DELETE FROM projects.architectures WHERE org_id IN ({orgs})",
            f"DELETE FROM projects.projects WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.api_tokens WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.api_tokens WHERE created_by IN ({users})",
            f"DELETE FROM identity.memberships WHERE org_id IN ({orgs})",
            f"DELETE FROM identity.memberships WHERE user_id IN ({users})",
            f"DELETE FROM identity.organizations WHERE id IN ({orgs})",
            f"DELETE FROM identity.users WHERE id IN ({users})",
        )
        parameters = {"org_pattern": "p4-%", "user_pattern": "dev+p4%@octopoda.local"}
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


# --- helpers ---------------------------------------------------------------------------------


def _architecture(client: TestClient, tenant: dict[str, Any]) -> str:
    """A fresh architecture: an import starts at revision 0, so tests never share a graph."""
    res = client.post(
        f"/v1/projects/{tenant['project']['id']}/architectures",
        headers=tenant["headers"],
        json={"name": f"orders-{uuid.uuid4().hex[:8]}"},
    )
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


def _start(
    client: TestClient,
    tenant: dict[str, Any],
    *,
    arc: str | None = None,
    key: str | None = None,
    payload: bytes | None = None,
    filename: str = "plan.json",
) -> Any:
    return client.post(
        f"/v1/projects/{tenant['project']['id']}/imports",
        headers={**tenant["headers"], "Idempotency-Key": key or uuid.uuid4().hex},
        data={"architecture": arc or _architecture(client, tenant)},
        files={"file": (filename, payload if payload is not None else PLAN.read_bytes(), "application/json")},
    )


def _wait(
    client: TestClient, tenant: dict[str, Any], job_id: str, *, timeout: float = 15.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/v1/imports/{job_id}", headers=tenant["headers"])
        assert res.status_code == 200, res.text
        body = res.json()
        if body["status"] in {"succeeded", "failed", "quarantined"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"import did not finish: {body}")


def _start_and_wait(client: TestClient, tenant: dict[str, Any], *, arc: str | None = None) -> dict[str, Any]:
    res = _start(client, tenant, arc=arc)
    assert res.status_code == 202, res.text
    return _wait(client, tenant, res.json()["id"])


# --- tests -----------------------------------------------------------------------------------


def test_upload_returns_202_with_a_queued_job(client: TestClient, tenant: dict[str, Any]) -> None:
    res = _start(client, tenant)
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["id"].startswith("imp_")
    assert body["status"] in {"queued", "running", "succeeded"}
    _wait(client, tenant, body["id"])


def test_the_import_maps_the_fixture_and_proposes(client: TestClient, tenant: dict[str, Any]) -> None:
    body = _start_and_wait(client, tenant)

    assert body["status"] == "succeeded", body
    assert body["coverage"]["total"] == 25
    assert body["coverage"]["generic"] == 2
    assert body["coverage"]["supported"] >= 22
    assert {entry["type"] for entry in body["unmapped"]} == {
        "aws_cloudwatch_dashboard",
        "aws_lambda_permission",
    }
    assert body["changeSetId"].startswith("cs_")
    assert body["proposalId"].startswith("prp_")
    assert body["redactionCount"] >= 1


def test_accepting_the_import_proposal_creates_a_version(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _architecture(client, tenant)
    body = _start_and_wait(client, tenant, arc=arc)
    proposal = client.get(f"/v1/proposals/{body['proposalId']}", headers=tenant["headers"])
    assert proposal.status_code == 200, proposal.text
    accepted = client.post(f"/v1/proposals/{body['proposalId']}/accept", headers=tenant["headers"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["revision"] == 1

    versions = client.get(f"/v1/architectures/{arc}/versions", headers=tenant["headers"])
    assert versions.status_code == 200, versions.text
    assert [version["seq"] for version in versions.json()["data"]] == [1]


def test_the_same_key_replays_and_other_bytes_conflict(client: TestClient, tenant: dict[str, Any]) -> None:
    key = uuid.uuid4().hex
    first = _start(client, tenant, key=key)
    assert first.status_code == 202, first.text
    _wait(client, tenant, first.json()["id"])

    again = _start(client, tenant, key=key)
    assert again.status_code == 202, again.text
    assert again.json()["id"] == first.json()["id"]

    other = json.loads(PLAN.read_text())
    other["terraform_version"] = "1.0.0-changed"
    conflict = _start(client, tenant, key=key, payload=json.dumps(other).encode())
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "OCTO_TF_409_IDEMPOTENCY_MISMATCH"


def test_the_progress_log_lists_the_steps(client: TestClient, tenant: dict[str, Any]) -> None:
    body = _start_and_wait(client, tenant)

    res = client.get(f"/v1/imports/{body['id']}/logs", headers=tenant["headers"])
    assert res.status_code == 200, res.text
    entries = res.json()["data"]
    steps = [entry["payload"].get("step") for entry in entries if entry["type"] == "job.progress"]
    assert steps == ["sanitize", "map", "propose", "done"]
    assert any(entry["type"] == "import.completed" for entry in entries)


def test_a_malformed_plan_is_rejected_before_a_job(client: TestClient, tenant: dict[str, Any]) -> None:
    res = _start(client, tenant, payload=b'{"not": "a plan"}')
    assert res.status_code == 422, res.text
    assert res.json()["error"]["code"] == "OCTO_TF_422_PLAN"


def test_another_tenant_cannot_read_the_job(client: TestClient, tenant: dict[str, Any]) -> None:
    body = _start_and_wait(client, tenant)
    email = f"dev+p4{uuid.uuid4().hex[:8]}@octopoda.local"
    other = client.post("/v1/auth/dev-token", json={"email": email}).json()
    res = client.get(f"/v1/imports/{body['id']}", headers={"Authorization": f"Bearer {other['accessToken']}"})
    assert res.status_code == 404


def test_no_secret_or_account_id_is_stored(client: TestClient, tenant: dict[str, Any]) -> None:
    body = _start_and_wait(client, tenant)
    assert body["status"] == "succeeded"

    async def scan() -> list[str]:
        engine = create_async_engine(get_settings().database_url)
        checks = {
            "terraform.import_jobs": (
                "SELECT count(*) FROM terraform.import_jobs "
                "WHERE plan_uri IS NOT NULL AND plan_uri LIKE :pattern"
            ),
            "warehouse.change_sets": (
                "SELECT count(*) FROM warehouse.change_sets WHERE ops::text LIKE :pattern"
            ),
            "warehouse.proposals": (
                "SELECT count(*) FROM warehouse.proposals "
                "WHERE diff::text LIKE :pattern OR impact::text LIKE :pattern"
            ),
            "warehouse.component_revisions": (
                "SELECT count(*) FROM warehouse.component_revisions WHERE document::text LIKE :pattern"
            ),
            "warehouse.connection_revisions": (
                "SELECT count(*) FROM warehouse.connection_revisions WHERE document::text LIKE :pattern"
            ),
        }
        hits: list[str] = []
        try:
            async with engine.connect() as conn:
                for table, statement in checks.items():
                    for pattern in ("%Octopoda-Demo-Passw0rd%", "%123456789012%"):
                        count = (await conn.execute(sa.text(statement), {"pattern": pattern})).scalar()
                        if count:
                            hits.append(f"{table}: {pattern}")
        finally:
            await engine.dispose()
        return hits

    assert asyncio.run(scan()) == []
