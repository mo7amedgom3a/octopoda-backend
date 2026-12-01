"""DSL against a real Postgres: import → accept → print → edit → compile → change set → print.

The printed head must equal the golden ``examples/orders-infra/orders.octo`` (modulo the header),
compiled ops must be accepted by the change-set route as-is, and nothing must be applied by
compile itself.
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

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "orders-infra"
PLAN = EXAMPLES / "plan.json"
GOLDEN = EXAMPLES / "orders.octo"
PREFIX = "dsl-"
EMAIL = "dev+dsl"


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM warehouse.graph_heads LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="database not available")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    settings = get_settings().model_copy(
        update={"s3_endpoint_url": None, "r2_endpoint_url": None, "realtime_enabled": False}
    )
    with TestClient(create_app(settings)) as c:
        yield c


def _new_tenant(client: TestClient) -> dict[str, Any]:
    email = f"{EMAIL}{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    slug = f"{PREFIX}{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "DSL tenant", "slug": slug}).json()[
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
            "layout.layouts",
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
            f"DELETE FROM identity.api_tokens WHERE created_by IN ({users})",  # noqa: S608 - fixed SQL, bound parameters
            f"DELETE FROM identity.memberships WHERE user_id IN ({users})",  # noqa: S608 - fixed SQL, bound parameters
            f"DELETE FROM identity.organizations WHERE id IN ({orgs})",  # noqa: S608 - fixed SQL, bound parameters
            f"DELETE FROM identity.users WHERE id IN ({users})",  # noqa: S608 - fixed SQL, bound parameters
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


def _architecture(client: TestClient, tenant: dict[str, Any], slug: str | None = None) -> dict[str, Any]:
    res = client.post(
        f"/v1/projects/{tenant['project']['id']}/architectures",
        headers=tenant["headers"],
        json={"name": slug or f"orders-{uuid.uuid4().hex[:8]}"},
    )
    assert res.status_code == 201, res.text
    return dict(res.json())


def _imported(client: TestClient, tenant: dict[str, Any]) -> dict[str, Any]:
    architecture = _architecture(client, tenant)
    started = client.post(
        f"/v1/projects/{tenant['project']['id']}/imports",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        data={"architecture": architecture["id"]},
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
    return architecture


def _head(client: TestClient, tenant: dict[str, Any], arc: str) -> dict[str, Any]:
    res = client.get(f"/v1/architectures/{arc}/dsl", headers=tenant["headers"])
    assert res.status_code == 200, res.text
    return dict(res.json())


def _compile(client: TestClient, tenant: dict[str, Any], arc: str, text: str, **extra: Any) -> dict[str, Any]:
    res = client.post(
        f"/v1/architectures/{arc}/dsl/compile", headers=tenant["headers"], json={"text": text, **extra}
    )
    assert res.status_code == 200, res.text
    return dict(res.json())


def _submit(client: TestClient, tenant: dict[str, Any], arc: str, compiled: dict[str, Any], line: int) -> Any:
    return client.post(
        f"/v1/architectures/{arc}/change-sets",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "baseRevision": compiled["baseRevision"],
            "source": {"component": "dsl", "ref": f"orders.octo:{line}"},
            "ops": compiled["ops"],
        },
    )


def _body(text: str) -> str:
    """The text without its header line (architecture slugs differ per test run)."""
    return text.split("\n", 2)[2]


# --- tests -----------------------------------------------------------------------------------


def test_imported_head_prints_the_golden_file(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _imported(client, tenant)
    head = _head(client, tenant, arc["id"])
    assert head["text"].startswith(f"architecture {arc['slug']}\n\n")
    assert _body(head["text"]) == _body(GOLDEN.read_text())
    assert head["revision"] >= 1

    # Compiling the printed head is a no-op, and compile never writes.
    compiled = _compile(client, tenant, arc["id"], head["text"])
    assert (compiled["ok"], compiled["ops"], compiled["diagnostics"]) == (True, [], [])
    assert _head(client, tenant, arc["id"])["revision"] == head["revision"]


def test_edit_compile_submit_round_trip(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _imported(client, tenant)
    head = _head(client, tenant, arc["id"])
    text = head["text"].replace("memory_size=1024", "memory_size=2048")
    text = text.replace("sqs orders-queue-dlq ", "sqs orders-dead-letters was orders-queue-dlq ")
    text += "orders -> orders-queue-dlq : publish [sqs:SendMessage]\n".replace(
        "orders-queue-dlq", "orders-dead-letters"
    )

    compiled = _compile(client, tenant, arc["id"], text)
    assert compiled["ok"], compiled["diagnostics"]
    assert compiled["baseRevision"] == head["revision"]
    assert compiled["summary"]["renamed"] == {"orders-queue-dlq": "orders-dead-letters"}
    assert compiled["summary"]["edgesAdded"] == 1
    assert all(op.get("targetId", "cmp_").startswith(("cmp_", "edg_")) for op in compiled["ops"])
    assert _head(client, tenant, arc["id"])["revision"] == head["revision"]  # still nothing applied

    applied = _submit(client, tenant, arc["id"], compiled, line=14)
    assert applied.status_code == 200, applied.text

    after = _head(client, tenant, arc["id"])
    assert after["revision"] == head["revision"] + 1
    assert "memory_size=2048" in after["text"]
    assert "sqs orders-dead-letters " in after["text"]
    assert "orders -> orders-dead-letters : publishes_to [sqs:SendMessage]" in after["text"]
    # The `was` clause left in the text is now a no-op.
    assert _compile(client, tenant, arc["id"], text)["ops"] == []


def test_stale_submit_is_a_409(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _imported(client, tenant)
    head = _head(client, tenant, arc["id"])
    first = _compile(client, tenant, arc["id"], head["text"] + "s3 first-bucket\n")
    second = _compile(client, tenant, arc["id"], head["text"] + "s3 second-bucket\n")
    assert _submit(client, tenant, arc["id"], first, line=1).status_code == 200
    stale = _submit(client, tenant, arc["id"], second, line=1)
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "OCTO_WH_409_STALE_REVISION"


def test_empty_architecture_adds_with_temp_ids(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _architecture(client, tenant)
    text = (
        "vpc main cidr_block=10.0.0.0/16\n"
        "  subnet private-a cidr_block=10.0.1.0/24\n"
        "    lambda api function_name=api role=arn:aws:iam::000000000000:role/api\n"
        "s3 assets\n"
        "api -> assets : read [s3:GetObject]\n"
    )
    compiled = _compile(client, tenant, arc["id"], text)
    assert compiled["ok"], compiled["diagnostics"]
    assert compiled["baseRevision"] == 0
    assert _submit(client, tenant, arc["id"], compiled, line=1).status_code == 200
    printed = _head(client, tenant, arc["id"])["text"]
    assert "    lambda api " in printed
    assert "api -> assets : reads_from [s3:GetObject]" in printed


def test_diagnostics_point_at_lines(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _architecture(client, tenant)
    compiled = _compile(client, tenant, arc["id"], "s3 bucket\n  lambda fn\nsqs Bad\n")
    assert not compiled["ok"]
    assert compiled["ops"] == []
    found = {(d["code"], d["line"]) for d in compiled["diagnostics"]}
    assert ("OCTO_DSL_PARSE_BAD_HANDLE", 3) in found
    assert ("OCTO_DSL_SEM_INVALID_PARENT", 2) in found


def test_version_text_and_parse_format_language(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _imported(client, tenant)
    versions = client.get(f"/v1/architectures/{arc['id']}/versions", headers=tenant["headers"]).json()["data"]
    res = client.get(
        f"/v1/architectures/{arc['id']}/versions/{versions[0]['id']}/dsl", headers=tenant["headers"]
    )
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("text/plain")
    assert _body(res.text) == _body(GOLDEN.read_text())

    parsed = client.post("/v1/dsl/parse", headers=tenant["headers"], json={"text": GOLDEN.read_text()}).json()
    assert parsed["ok"] and parsed["architecture"] == "orders-infra"
    formatted = client.post(
        "/v1/dsl/format", headers=tenant["headers"], json={"text": "sqs   a  # c\n"}
    ).json()
    assert formatted == {"ok": True, "text": "sqs a\n", "diagnostics": []}
    language = client.get("/v1/dsl/language", headers=tenant["headers"]).json()
    assert {kind["token"] for kind in language["kinds"]} >= {"vpc", "lambda", "rds"}


def test_etag_and_not_modified(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _architecture(client, tenant)
    first = client.get(f"/v1/architectures/{arc['id']}/dsl", headers=tenant["headers"])
    etag = first.headers["etag"]
    again = client.get(
        f"/v1/architectures/{arc['id']}/dsl", headers={**tenant["headers"], "If-None-Match": etag}
    )
    assert again.status_code == 304


def test_cross_tenant_reads_are_404(client: TestClient, tenant: dict[str, Any]) -> None:
    arc = _architecture(client, tenant)
    other = _new_tenant(client)
    assert client.get(f"/v1/architectures/{arc['id']}/dsl", headers=other["headers"]).status_code == 404
    res = client.post(
        f"/v1/architectures/{arc['id']}/dsl/compile", headers=other["headers"], json={"text": ""}
    )
    assert res.status_code == 404


def test_read_token_compiles_and_a_token_without_arch_read_is_403(
    client: TestClient, tenant: dict[str, Any]
) -> None:
    arc = _architecture(client, tenant)
    slug = tenant["org"]["slug"]

    def token(scopes: list[str]) -> dict[str, str]:
        created = client.post(
            f"/v1/orgs/{slug}/tokens",
            headers=tenant["headers"],
            json={"name": f"t-{uuid.uuid4().hex[:6]}", "kind": "ci", "scopes": scopes},
        )
        assert created.status_code == 201, created.text
        return {"Authorization": f"Bearer {created.json()['secret']}"}

    readable = client.post(
        f"/v1/architectures/{arc['id']}/dsl/compile", headers=token(["arch:read"]), json={"text": "s3 a\n"}
    )
    assert readable.status_code == 200, readable.text
    denied = client.get(f"/v1/architectures/{arc['id']}/dsl", headers=token(["evidence:read"]))
    assert denied.status_code == 403


def test_oversized_text_is_413(client: TestClient, tenant: dict[str, Any]) -> None:
    res = client.post("/v1/dsl/parse", headers=tenant["headers"], json={"text": "#" * (256 * 1024 + 1)})
    assert res.status_code == 413
    assert res.json()["error"]["code"] == "OCTO_DSL_413_TOO_LARGE"
