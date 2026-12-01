"""Audit + Sync Health against a real Postgres, driven by the real flows that report to them.

Import → accept → DSL save → rejected DSL save → export, then read ``/sync-health``,
``/sync-attempts`` and ``/orgs/{org}/audit``. Tokens and tenancy are checked on both surfaces.
"""

import asyncio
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
PREFIX = "aus-"
EMAIL = "dev+aus"


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM audit.events LIMIT 0"))
                await conn.execute(sa.text("SELECT 1 FROM sync.adapter_states LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="database not available")


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    settings = get_settings().model_copy(
        update={
            "s3_endpoint_url": None,
            "r2_endpoint_url": None,
            "r2_access_key_id": None,
            "r2_secret_access_key": None,
            "realtime_enabled": False,
            "artifacts_dir": str(tmp_path_factory.mktemp("artifacts")),
            "terraform_plugin_dir": None,
        }
    )
    with TestClient(create_app(settings)) as c:
        yield c


def _new_tenant(client: TestClient) -> dict[str, Any]:
    email = f"{EMAIL}{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    slug = f"{PREFIX}{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "Audit tenant", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{org['slug']}/projects", headers=headers, json={"name": "Orders"}).json()
    return {"headers": headers, "org": org, "project": project}


@pytest.fixture(scope="module")
def tenant(client: TestClient) -> dict[str, Any]:
    return _new_tenant(client)


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        tables = (
            "terraform.export_jobs",
            "terraform.import_jobs",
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


# --- helpers ---------------------------------------------------------------------------------


def _architecture(client: TestClient, tenant: dict[str, Any]) -> dict[str, Any]:
    res = client.post(
        f"/v1/projects/{tenant['project']['id']}/architectures",
        headers=tenant["headers"],
        json={"name": f"orders-{uuid.uuid4().hex[:8]}"},
    )
    assert res.status_code == 201, res.text
    return dict(res.json())


def _import_and_accept(client: TestClient, tenant: dict[str, Any], arc: str) -> dict[str, Any]:
    started = client.post(
        f"/v1/projects/{tenant['project']['id']}/imports",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        data={"architecture": arc},
        files={"file": ("plan.json", PLAN.read_bytes(), "application/json")},
    )
    assert started.status_code == 202, started.text
    body: dict[str, Any] = {}
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        body = client.get(f"/v1/imports/{started.json()['id']}", headers=tenant["headers"]).json()
        if body["status"] in {"succeeded", "failed", "quarantined"}:
            break
        time.sleep(0.05)
    assert body["status"] == "succeeded", body
    accepted = client.post(f"/v1/proposals/{body['proposalId']}/accept", headers=tenant["headers"])
    assert accepted.status_code == 200, accepted.text
    return body


def _health(
    client: TestClient, tenant: dict[str, Any], headers: dict[str, str] | None = None
) -> dict[str, Any]:
    res = client.get(
        f"/v1/projects/{tenant['project']['id']}/sync-health", headers=headers or tenant["headers"]
    )
    assert res.status_code == 200, res.text
    return dict(res.json())


def _adapter(health: dict[str, Any], component: str) -> dict[str, Any]:
    return next(a for a in health["adapters"] if a["component"] == component)


def _audit(client: TestClient, tenant: dict[str, Any], **params: str) -> list[dict[str, Any]]:
    res = client.get(f"/v1/orgs/{tenant['org']['slug']}/audit", headers=tenant["headers"], params=params)
    assert res.status_code == 200, res.text
    return list(res.json()["data"])


def _dsl_save(client: TestClient, tenant: dict[str, Any], arc: str, text: str) -> Any:
    compiled = client.post(
        f"/v1/architectures/{arc}/dsl/compile", headers=tenant["headers"], json={"text": text}
    ).json()
    return client.post(
        f"/v1/architectures/{arc}/change-sets",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "baseRevision": compiled["baseRevision"],
            "source": {"component": "dsl", "ref": "a.octo:1"},
            "ops": compiled["ops"],
        },
    )


# --- tests -----------------------------------------------------------------------------------


def test_a_new_project_is_idle(client: TestClient) -> None:
    fresh = _new_tenant(client)
    health = _health(client, fresh)
    assert health["status"] == "idle"
    components = {a["component"] for a in health["adapters"]}
    assert {"dsl", "terraform-import", "scanners", "cost", "mcp", "agents", "github"} <= components


def test_import_reports_coverage_and_is_degraded_by_generic_types(
    client: TestClient, tenant: dict[str, Any]
) -> None:
    arc = _architecture(client, tenant)["id"]
    job = _import_and_accept(client, tenant, arc)

    adapter = _adapter(_health(client, tenant), "terraform-import")
    assert adapter["status"] == "degraded"
    assert adapter["coverage"] == {"supported": 23, "generic": 2, "total": 25}
    assert any("generic" in reason for reason in adapter["reasons"])
    assert adapter["lastAttempt"]["status"] == "succeeded"

    actions = [e["action"] for e in _audit(client, tenant, projectId=tenant["project"]["id"])]
    for expected in (
        "import.started",
        "proposal.created",
        "import.finished",
        "proposal.accepted",
        "change_set.applied",
    ):
        assert expected in actions, (expected, actions)
    finished = _audit(client, tenant, action="import.finished")[0]
    assert finished["subjectId"] == job["id"]
    assert finished["outcome"] == "success"


def test_dsl_saves_report_health_and_rejections_are_audited(
    client: TestClient, tenant: dict[str, Any]
) -> None:
    arc = _architecture(client, tenant)["id"]
    assert _dsl_save(client, tenant, arc, "s3 assets\n").status_code == 200
    assert _adapter(_health(client, tenant), "dsl")["status"] == "healthy"

    # A change set the warehouse rejects (lambda inside an S3 bucket) is stored, audited and makes
    # the DSL adapter `error` until the next good save.
    rejected = client.post(
        f"/v1/architectures/{arc}/change-sets",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "baseRevision": 1,
            "source": {"component": "dsl", "ref": "a.octo:2"},
            "ops": [
                {
                    "op": "component.add",
                    "component": {"tempId": "b", "handle": "bucket", "kind": "aws_s3_bucket"},
                },
                {
                    "op": "component.add",
                    "component": {
                        "tempId": "f",
                        "handle": "fn",
                        "kind": "aws_lambda_function",
                        "parentId": "b",
                    },
                },
            ],
        },
    )
    assert rejected.status_code == 400, rejected.text
    dsl = _adapter(_health(client, tenant), "dsl")
    assert dsl["status"] == "error"
    assert dsl["reasons"][0].startswith("last attempt failed")

    event = _audit(client, tenant, action="change_set.rejected")[0]
    assert event["outcome"] == "failure"
    assert event["detail"]["sourceRef"] == "a.octo:2"
    assert event["detail"]["issues"][0]["code"].startswith("OCTO_WH_400")

    assert _dsl_save(client, tenant, arc, "s3 assets\ns3 more\n").status_code == 200
    assert _adapter(_health(client, tenant), "dsl")["status"] == "healthy"


def test_attempt_history_and_registry(client: TestClient, tenant: dict[str, Any]) -> None:
    res = client.get(
        f"/v1/projects/{tenant['project']['id']}/sync-attempts",
        headers=tenant["headers"],
        params={"component": "dsl"},
    )
    assert res.status_code == 200, res.text
    attempts = res.json()["data"]
    assert attempts and all(a["component"] == "dsl" and a["id"].startswith("syn_") for a in attempts)
    assert attempts[0]["changeSetId"].startswith("cs_")

    bad = client.get(
        f"/v1/projects/{tenant['project']['id']}/sync-attempts",
        headers=tenant["headers"],
        params={"component": "ftp"},
    )
    assert bad.status_code == 422

    registry = client.get("/v1/adapters", headers=tenant["headers"]).json()
    github = next(a for a in registry if a["component"] == "github")
    assert (github["enabled"], github["displayName"]) == (True, "Git repository")


def test_token_lifecycle_is_audited_without_the_secret(client: TestClient, tenant: dict[str, Any]) -> None:
    slug = tenant["org"]["slug"]
    created = client.post(
        f"/v1/orgs/{slug}/tokens",
        headers=tenant["headers"],
        json={"name": "ci", "kind": "ci", "scopes": ["arch:read"]},
    ).json()
    token_id = created["token"]["id"] if "token" in created else created["id"]
    revoked = client.delete(f"/v1/orgs/{slug}/tokens/{token_id}", headers=tenant["headers"])
    assert revoked.status_code in {200, 204}, revoked.text
    client.delete(f"/v1/orgs/{slug}/tokens/{token_id}", headers=tenant["headers"])  # second revoke: no event

    events = _audit(client, tenant, subjectId=token_id)
    assert [e["action"] for e in events] == ["token.revoked", "token.created"]
    assert events[1]["detail"]["scopes"] == ["arch:read"]
    assert created["secret"] not in str(events)
    assert events[0]["requestId"].startswith("req_")


def test_audit_requires_admin_and_is_tenant_scoped(client: TestClient, tenant: dict[str, Any]) -> None:
    slug = tenant["org"]["slug"]

    def token(scopes: list[str]) -> dict[str, str]:
        created = client.post(
            f"/v1/orgs/{slug}/tokens",
            headers=tenant["headers"],
            json={"name": f"t-{uuid.uuid4().hex[:6]}", "kind": "ci", "scopes": scopes},
        )
        assert created.status_code == 201, created.text
        return {"Authorization": f"Bearer {created.json()['secret']}"}

    assert client.get(f"/v1/orgs/{slug}/audit", headers=token(["arch:read"])).status_code == 403
    other = _new_tenant(client)
    assert client.get(f"/v1/orgs/{slug}/audit", headers=other["headers"]).status_code == 404
    assert (
        client.get(
            f"/v1/projects/{tenant['project']['id']}/sync-health", headers=other["headers"]
        ).status_code
        == 404
    )
    # A read token can see Sync Health (it is a project read), but not the audit log.
    assert _health(client, tenant, token(["arch:read"]))["projectId"] == tenant["project"]["id"]


def test_audit_pagination_and_filters(client: TestClient, tenant: dict[str, Any]) -> None:
    slug = tenant["org"]["slug"]
    first = client.get(f"/v1/orgs/{slug}/audit", headers=tenant["headers"], params={"limit": 2}).json()
    assert len(first["data"]) == 2 and first["nextCursor"]
    second = client.get(
        f"/v1/orgs/{slug}/audit",
        headers=tenant["headers"],
        params={"limit": 2, "cursor": first["nextCursor"]},
    ).json()
    assert {e["id"] for e in first["data"]}.isdisjoint({e["id"] for e in second["data"]})
    assert (
        client.get(f"/v1/orgs/{slug}/audit", headers=tenant["headers"], params={"cursor": "x"}).status_code
        == 422
    )
