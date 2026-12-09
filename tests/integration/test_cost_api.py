"""Cost API against a real Postgres (skipped when the migrated ``cost`` schema is unavailable).

Seeds the rate cards (an idempotent upsert), then exercises both entry points: a plain service list
and a stored architecture built through the warehouse change-set API.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.main import create_app
from app.modules.cost.application.rate_cards import load_rate_cards
from app.modules.cost.application.services import CostService
from app.modules.cost.infrastructure.repositories import SqlSkuRepository

_ORG_PATTERN = "cost-%"
_USER_PATTERN = "dev+cost%@octopoda.local"


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM cost.skus LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="cost schema not available")


def _seed_rates() -> None:
    async def run() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with async_sessionmaker(engine)() as session, session.begin():
                await CostService(SqlSkuRepository(session)).sync_rate_cards(load_rate_cards())
        finally:
            await engine.dispose()

    asyncio.run(run())


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    _seed_rates()
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        tables = (
            "cost.usage_assumptions",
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
                    await conn.execute(
                        sa.text(statement), {"org_pattern": _ORG_PATTERN, "user_pattern": _USER_PATTERN}
                    )
        finally:
            await engine.dispose()

    asyncio.run(purge())


# --- helpers -----------------------------------------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _sign_in(client: TestClient) -> str:
    res = client.post("/v1/auth/dev-token", json={"email": f"dev+cost{uuid.uuid4().hex[:10]}@octopoda.local"})
    assert res.status_code == 200, res.text
    return str(res.json()["accessToken"])


def _architecture(client: TestClient, token: str) -> str:
    suffix = uuid.uuid4().hex[:10]
    org = client.post(
        "/v1/orgs", json={"name": f"Cost {suffix}", "slug": f"cost-{suffix}"}, headers=_auth(token)
    )
    assert org.status_code == 201, org.text
    slug = org.json()["organization"]["slug"]
    project = client.post(f"/v1/orgs/{slug}/projects", json={"name": "Shop"}, headers=_auth(token))
    assert project.status_code == 201, project.text
    arc = client.post(
        f"/v1/projects/{project.json()['id']}/architectures", json={"name": "api"}, headers=_auth(token)
    )
    assert arc.status_code == 201, arc.text
    return str(arc.json()["id"])


def _component(
    temp: str, handle: str, kind: str, parent: str | None = None, **overrides: Any
) -> dict[str, Any]:
    component: dict[str, Any] = {"tempId": temp, "handle": handle, "kind": kind, "overrides": overrides}
    if parent:
        component["parentId"] = parent
    return {"op": "component.add", "component": component}


GOLDEN = {
    "defaultRegion": "us-east-1",
    "profile": "growth",
    "services": [
        {"id": "vpc", "type": "aws_vpc"},
        {
            "id": "pub-a",
            "type": "aws_subnet",
            "parentId": "vpc",
            "config": {"tier": "public", "availability_zone": "us-east-1a"},
        },
        {
            "id": "priv-a",
            "type": "aws_subnet",
            "parentId": "vpc",
            "config": {"tier": "private", "availability_zone": "us-east-1a"},
        },
        {
            "id": "priv-b",
            "type": "aws_subnet",
            "parentId": "vpc",
            "config": {"tier": "private", "availability_zone": "us-east-1b"},
        },
        {"id": "nat", "type": "aws_nat_gateway", "parentId": "pub-a"},
        {"id": "alb", "type": "aws_lb", "parentId": "pub-a"},
        {"id": "fn", "type": "aws_lambda_function", "parentId": "priv-a", "config": {"memory_size": 512}},
        {"id": "logs", "type": "aws_cloudwatch_log_group", "ownerId": "fn"},
        {
            "id": "db",
            "type": "aws_db_instance",
            "parentId": "priv-b",
            "config": {"instance_class": "db.t4g.medium", "allocated_storage": 100, "multi_az": True},
        },
        {"id": "bucket", "type": "aws_s3_bucket"},
        {"id": "q", "type": "aws_sqs_queue"},
    ],
    "connections": [
        {"fromId": "alb", "toId": "fn", "intent": "invokes"},
        {"fromId": "fn", "toId": "bucket", "intent": "writes_to", "gbPerMonth": 200},
        {"fromId": "fn", "toId": "db", "intent": "reads_writes", "gbPerMonth": 30},
        {"fromId": "fn", "toId": "q", "intent": "publishes_to"},
    ],
}


# --- tests -------------------------------------------------------------------------------------


def test_list_estimate_matches_the_engine(client: TestClient) -> None:
    res = client.post("/v1/cost/estimates", json=GOLDEN, headers=_auth(_sign_in(client)))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["totalMonthlyCents"] == 25034
    assert body["hiddenMonthlyCents"] == 12470
    assert body["priceBookVersion"].startswith("pb_")
    nat_lines = [line for line in body["lines"] if line["rule"] == "nat_processing"]
    assert nat_lines
    assert any("gateway VPC endpoint" in (line["hint"] or "") for line in nat_lines)
    assert body["unpriced"] == []


def test_unknown_region_is_a_422_with_supported_regions(client: TestClient) -> None:
    payload = {**GOLDEN, "defaultRegion": "mars-north-1"}
    res = client.post("/v1/cost/estimates", json=payload, headers=_auth(_sign_in(client)))
    assert res.status_code == 422, res.text
    error = res.json()["error"]
    assert error["code"] == "OCTO_COST_UNSUPPORTED_REGION"
    assert "us-east-1" in error["details"]["supported"]


def test_estimates_require_authentication(client: TestClient) -> None:
    assert client.post("/v1/cost/estimates", json=GOLDEN).status_code == 401
    assert client.get("/v1/cost/profiles").status_code == 401
    assert client.get("/v1/cost/models").status_code == 401


def test_profiles(client: TestClient) -> None:
    res = client.get("/v1/cost/profiles", headers=_auth(_sign_in(client)))
    assert res.status_code == 200
    assert [p["name"] for p in res.json()] == ["sandbox", "growth", "scale"]


def test_models_are_the_sample_catalog(client: TestClient) -> None:
    res = client.get("/v1/cost/models", headers=_auth(_sign_in(client)))
    assert res.status_code == 200
    models = {model["id"]: model for model in res.json()}
    assert {"claude-3-5-sonnet", "claude-3-haiku", "deepseek-v3.2", "deepseek-r1", "nova-pro"} <= set(models)
    assert models["claude-3-5-sonnet"]["inputPerMillion"] == 3.0
    assert models["deepseek-r1"]["outputPerMillion"] == 5.4


def test_architecture_estimate_prices_the_live_graph(client: TestClient) -> None:
    token = _sign_in(client)
    arc = _architecture(client, token)
    ops = [
        _component("vpc", "shop-vpc", "aws_vpc", cidr_block="10.0.0.0/16"),
        _component(
            "sub",
            "shop-private-a",
            "aws_subnet",
            "vpc",
            cidr_block="10.0.1.0/24",
            availability_zone="us-east-1a",
        ),
        _component("fn", "shop-api", "aws_lambda_function", "sub"),
        _component("bucket", "shop-files", "aws_s3_bucket"),
        {"op": "edge.add", "edge": {"tempId": "e1", "fromId": "fn", "toId": "bucket", "intent": "writes_to"}},
    ]
    applied = client.post(
        f"/v1/architectures/{arc}/change-sets",
        json={"baseRevision": 0, "source": {"component": "dsl"}, "ops": ops},
        headers={**_auth(token), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert applied.status_code in {200, 201}, applied.text

    res = client.post(
        f"/v1/architectures/{arc}/cost-estimate",
        json={
            "region": "us-east-1",
            "profile": "sandbox",
            "serviceUsage": {"shop-files": {"storage_gb": 500}},
        },
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert all(line["serviceId"].startswith("cmp_") for line in body["lines"])
    storage = next(line for line in body["lines"] if line["label"] == "S3 Standard storage")
    assert storage["quantity"] == 500
    assert body["totalMonthlyCents"] > 0


def test_another_tenants_architecture_is_404(client: TestClient) -> None:
    arc = _architecture(client, _sign_in(client))
    res = client.post(f"/v1/architectures/{arc}/cost-estimate", json={}, headers=_auth(_sign_in(client)))
    assert res.status_code == 404


# --- scenarios ---------------------------------------------------------------------------------


def _shop(client: TestClient, token: str) -> str:
    arc = _architecture(client, token)
    ops = [
        _component("web", "shop-web", "aws_instance", instance_type="t3.medium"),
        _component("db", "shop-db", "aws_db_instance", engine="postgres", instance_class="db.t3.medium"),
        _component("fn", "shop-api", "aws_lambda_function", memory_size=1024),
    ]
    applied = client.post(
        f"/v1/architectures/{arc}/change-sets",
        json={"baseRevision": 0, "source": {"component": "dsl"}, "ops": ops},
        headers={**_auth(token), "Idempotency-Key": uuid.uuid4().hex},
    )
    assert applied.status_code in {200, 201}, applied.text
    return arc


def test_cost_scenario_returns_levers_and_analyses(client: TestClient) -> None:
    token = _sign_in(client)
    arc = _shop(client, token)
    res = client.post(
        f"/v1/architectures/{arc}/cost-scenario",
        json={
            "region": "us-east-1",
            "changes": {"services": {"shop-web": {"instanceType": "m5.large"}}},
            "sensitivity": [
                {"serviceId": "shop-db", "lever": "instance_class"},
                {"lever": "requests_per_month"},
            ],
            "tornado": True,
            "range": True,
        },
        headers=_auth(token),
    )
    # Lever keys are the engine's names, sent as given (not camel-cased) inside ``services``.
    assert res.status_code == 422, res.text
    res = client.post(
        f"/v1/architectures/{arc}/cost-scenario",
        json={
            "region": "us-east-1",
            "changes": {"services": {"shop-web": {"instance_type": "m5.large", "count": 2}}},
            "sensitivity": [
                {"serviceId": "shop-db", "lever": "instance_class"},
                {"lever": "requests_per_month"},
            ],
            "tornado": True,
            "range": True,
        },
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["deltaCents"] > 0
    web = next(item for item in body["services"] if item["handle"] == "shop-web")
    assert web["scenarioCents"] > web["baselineCents"]
    levers = {lever["key"]: lever for lever in web["levers"]}
    assert levers["instance_type"]["current"] == "m5.large"
    assert any(
        option["value"] == "t3.micro" and option["unitPrice"] for option in levers["instance_type"]["options"]
    )
    assert levers["count"]["current"] == 2
    assert [curve["lever"] for curve in body["sensitivity"]] == ["instance_class", "requests_per_month"]
    assert body["sensitivity"][1]["serviceId"] is None
    assert body["tornado"] and body["tornado"][0]["swingCents"] >= body["tornado"][-1]["swingCents"]
    band = body["range"]
    assert band["lowCents"] <= band["expectedCents"] <= band["highCents"]
    assert band["expectedCents"] == body["scenario"]["totalMonthlyCents"]


def test_apply_scenario_saves_usage_and_proposes_config(client: TestClient) -> None:
    token = _sign_in(client)
    arc = _shop(client, token)
    region = {"region": "us-east-1"}
    before = client.post(f"/v1/architectures/{arc}/cost-estimate", json=region, headers=_auth(token)).json()

    res = client.post(
        f"/v1/architectures/{arc}/cost-scenario/apply",
        json={
            **region,
            "changes": {
                "services": {"shop-web": {"instance_type": "t4g.medium", "count": 3}},
                "global": {"requests_per_month": 20000000},
            },
        },
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    applied = res.json()
    assert applied["assumptionsSaved"] is True
    assert applied["proposalId"].startswith("prp_")

    # Usage applies at once (3 instances, 20M requests); the instance type waits for the proposal.
    after = client.post(f"/v1/architectures/{arc}/cost-estimate", json=region, headers=_auth(token)).json()
    assert after["totalMonthlyCents"] > before["totalMonthlyCents"]
    web_lines = [line for line in after["lines"] if "EC2 t3.medium" in line["label"]]
    assert web_lines and web_lines[0]["formula"]

    proposal = client.get(f"/v1/proposals/{applied['proposalId']}", headers=_auth(token))
    assert proposal.status_code == 200, proposal.text
    assert "t4g.medium" in proposal.text


def test_apply_rejects_unknown_levers(client: TestClient) -> None:
    token = _sign_in(client)
    arc = _shop(client, token)
    res = client.post(
        f"/v1/architectures/{arc}/cost-scenario/apply",
        json={"region": "us-east-1", "changes": {"services": {"shop-web": {"colour": "red"}}}},
        headers=_auth(token),
    )
    assert res.status_code == 422, res.text
    assert res.json()["error"]["paths"] == ["services.shop-web.colour"]
