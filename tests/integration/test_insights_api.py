"""Insights API against a real Postgres: org dashboards over priced and unpriced architectures.

A deterministic fake sandbox produces one HIGH finding and a saved estimate for the priced
architecture (us-east-1). The unpriced one lives in a region with no prices loaded, so the
dashboards report ``costStatus`` instead of failing.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.deps import build_scan_pipeline, get_run_runner
from app.core.config import get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app
from app.modules.evidence.application.runner import RunRunner
from tests.integration.test_evidence_api import (
    SETTINGS,
    FakeSandbox,
    _apply,
    _auth,
    _database_ready,
    _seed_rates,
    _start_run,
    _wait,
)

pytestmark = pytest.mark.skipif(not _database_ready(), reason="evidence schema not available")

UNPRICED_REGION = "af-south-1"  # no rate card ships prices for it


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    _seed_rates()
    app = create_app(SETTINGS)
    app.dependency_overrides[get_run_runner] = lambda: RunRunner(
        pipeline=lambda session: build_scan_pipeline(session, SETTINGS),
        sandbox=FakeSandbox(),
    )
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE 'ins-%'"
        users = "SELECT id FROM identity.users WHERE email LIKE 'dev+ins%@octopoda.local'"
        tables = (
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


def _sign_in(client: TestClient) -> str:
    email = f"dev+ins{uuid.uuid4().hex[:8]}@octopoda.local"
    response = client.post("/v1/auth/dev-token", json={"email": email})
    assert response.status_code == 200, response.text
    return str(response.json()["accessToken"])


def _org(client: TestClient, token: str) -> str:
    suffix = uuid.uuid4().hex[:10]
    org = client.post(
        "/v1/orgs", headers=_auth(token), json={"name": f"Insights {suffix}", "slug": f"ins-{suffix}"}
    )
    assert org.status_code == 201, org.text
    return str(org.json()["organization"]["slug"])


def _project(client: TestClient, token: str, org: str, name: str) -> dict[str, Any]:
    project = client.post(f"/v1/orgs/{org}/projects", headers=_auth(token), json={"name": name})
    assert project.status_code == 201, project.text
    return dict(project.json())


def _architecture(client: TestClient, token: str, project_id: str, name: str, region: str) -> str:
    created = client.post(
        f"/v1/projects/{project_id}/architectures",
        headers=_auth(token),
        json={"name": name, "region": region, "environment": "prod"},
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


def _get(client: TestClient, token: str, path: str) -> dict[str, Any]:
    response = client.get(path, headers=_auth(token))
    assert response.status_code == 200, response.text
    return dict(response.json())


# --- tests -----------------------------------------------------------------------------------


def test_empty_org_dashboards_are_zero(client: TestClient) -> None:
    token = _sign_in(client)
    org = _org(client, token)

    assert _get(client, token, f"/v1/orgs/{org}/architectures") == {"data": []}

    overview = _get(client, token, f"/v1/orgs/{org}/overview")
    assert overview["counts"] == {
        "projects": 0,
        "architectures": 0,
        "versionsLast7Days": 0,
        "openProposals": 0,
        "pricedArchitectures": 0,
    }
    assert overview["totalMonthlyCents"] == 0
    assert overview["findings"]["total"] == 0
    assert overview["topCost"] == []
    assert overview["activityVisible"] is True  # the creator is the org owner

    cost = _get(client, token, f"/v1/orgs/{org}/cost-summary")
    assert cost["totalMonthlyCents"] == 0
    assert cost["byArchitecture"] == [] and cost["unpricedArchitectures"] == []

    security = _get(client, token, f"/v1/orgs/{org}/security-summary")
    assert security["findings"]["total"] == 0
    assert security["byArchitecture"] == [] and security["topRules"] == []


def test_priced_and_unpriced_architectures(client: TestClient) -> None:
    token = _sign_in(client)
    org = _org(client, token)
    orders = _project(client, token, org, "Orders")
    billing = _project(client, token, org, "Billing")
    priced = _architecture(client, token, orders["id"], "orders-api", "us-east-1")
    unpriced = _architecture(client, token, billing["id"], "billing-api", UNPRICED_REGION)
    tenant = {"token": token, "arc": priced}

    version = _apply(client, tenant, "invoices")
    run = _start_run(client, tenant, version)
    assert run.status_code in {200, 201, 202}, run.text
    assert _wait(client, tenant, run.json()["id"])["status"] in {"passed", "failed"}

    rows = {row["id"]: row for row in _get(client, token, f"/v1/orgs/{org}/architectures")["data"]}
    assert set(rows) == {priced, unpriced}
    a, b = rows[priced], rows[unpriced]
    assert a["costStatus"] == "priced" and a["monthlyCents"] is not None
    assert a["projectName"] == "Orders" and a["latestVersion"]["id"] == version
    assert a["findings"]["high"] == 1 and a["findings"]["total"] == 1
    assert a["lastScanAt"] is not None
    assert b["costStatus"] == "unsupported_region" and b["monthlyCents"] is None
    assert b["latestVersion"] is None and b["findings"]["total"] == 0

    filtered = _get(client, token, f"/v1/orgs/{org}/architectures?projectId={billing['id']}")["data"]
    assert [row["id"] for row in filtered] == [unpriced]

    overview = _get(client, token, f"/v1/orgs/{org}/overview")
    assert overview["counts"]["projects"] == 2
    assert overview["counts"]["architectures"] == 2
    assert overview["counts"]["versionsLast7Days"] == 1
    assert overview["counts"]["pricedArchitectures"] == 1
    assert overview["totalMonthlyCents"] == a["monthlyCents"]
    assert overview["findings"]["high"] == 1
    assert [item["architecture"]["id"] for item in overview["topCost"]] == [priced]
    assert overview["recentActivity"], "the owner sees recent audit events"

    cost = _get(client, token, f"/v1/orgs/{org}/cost-summary")
    assert cost["totalMonthlyCents"] == a["monthlyCents"]
    assert [item["key"] for item in cost["byProject"]] == [orders["id"]]
    assert [item["key"] for item in cost["byRegion"]] == ["us-east-1"]
    assert sum(item["monthlyCents"] for item in cost["byCategory"]) == a["monthlyCents"]
    assert [item["architecture"]["id"] for item in cost["unpricedArchitectures"]] == [unpriced]
    assert cost["unpricedArchitectures"][0]["costStatus"] == "unsupported_region"

    security = _get(client, token, f"/v1/orgs/{org}/security-summary")
    assert security["findings"]["high"] == 1
    assert security["scannedArchitectures"] == 1 and security["unscannedArchitectures"] == 1
    assert security["byArchitecture"][0]["architecture"]["id"] == priced
    assert security["topRules"][0]["ruleId"] == "CKV_AWS_145"
    assert security["topRules"][0]["count"] == 1


def _set_run(run_id: str, *, status: str, age_minutes: int = 0) -> None:
    async def update() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.text(
                        "UPDATE evidence.runs SET status = :status, "
                        "created_at = now() - make_interval(mins => :age) WHERE id = :id"
                    ),
                    {"status": status, "age": age_minutes, "id": decode(run_id, IdPrefix.RUN)},
                )
        finally:
            await engine.dispose()

    asyncio.run(update())


def test_a_running_scan_shows_as_scanning(client: TestClient) -> None:
    token = _sign_in(client)
    org = _org(client, token)
    project = _project(client, token, org, "Scans")
    arc = _architecture(client, token, project["id"], "scan-api", "us-east-1")
    tenant = {"token": token, "arc": arc}
    run = _start_run(client, tenant, _apply(client, tenant, "logs"))
    run_id = run.json()["id"]
    _wait(client, tenant, run_id)

    def scanning() -> tuple[str | None, str | None]:
        row = _get(client, token, f"/v1/orgs/{org}/architectures")["data"][0]
        security = _get(client, token, f"/v1/orgs/{org}/security-summary")["byArchitecture"][0]
        return row["scanningRunId"], security["scanningRunId"]

    assert scanning() == (None, None)
    _set_run(run_id, status="running")
    assert scanning() == (run_id, run_id)
    # A run stuck for hours is not "scanning".
    _set_run(run_id, status="running", age_minutes=180)
    assert scanning() == (None, None)


def test_cost_history_is_oldest_first(client: TestClient) -> None:
    token = _sign_in(client)
    org = _org(client, token)
    project = _project(client, token, org, "History")
    arc = _architecture(client, token, project["id"], "history-api", "us-east-1")
    tenant = {"token": token, "arc": arc}

    first = _apply(client, tenant, "first")
    run = _start_run(client, tenant, first)
    _wait(client, tenant, run.json()["id"])
    second = _apply(client, tenant, "second")  # never scanned: no estimate

    history = _get(client, token, f"/v1/architectures/{arc}/cost-history")
    assert history["currency"] == "USD"
    assert [point["versionId"] for point in history["data"]] == [first, second]
    assert [point["seq"] for point in history["data"]] == sorted(point["seq"] for point in history["data"])
    assert history["data"][0]["totalCents"] is not None
    assert history["data"][1]["totalCents"] is None

    limited = _get(client, token, f"/v1/architectures/{arc}/cost-history?limit=1")
    assert [point["versionId"] for point in limited["data"]] == [second]


def test_other_tenants_get_404(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _org(client, owner)
    project = _project(client, owner, org, "Private")
    arc = _architecture(client, owner, project["id"], "private-api", "us-east-1")

    stranger = _sign_in(client)
    for path in (
        f"/v1/orgs/{org}/architectures",
        f"/v1/orgs/{org}/overview",
        f"/v1/orgs/{org}/cost-summary",
        f"/v1/orgs/{org}/security-summary",
        f"/v1/architectures/{arc}/cost-history",
    ):
        response = client.get(path, headers=_auth(stranger))
        assert response.status_code == 404, (path, response.text)
