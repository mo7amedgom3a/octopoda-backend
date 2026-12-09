"""Evidence API against a real Postgres: scan → findings/cost → replay and re-run idempotency.

The sandbox is a deterministic fake (no Checkov/Temporal needed): the test exercises the run
lifecycle, Checkov normalization, target mapping, the in-house cost snapshot and the read API.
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

from app.api.deps import build_auto_scan_sweeper, build_scan_pipeline, get_run_runner
from app.core.config import get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app
from app.modules.cost.application.rate_cards import load_rate_cards
from app.modules.cost.application.services import CostService
from app.modules.cost.infrastructure.repositories import SqlSkuRepository
from app.modules.evidence.application.runner import RunRunner
from app.modules.evidence.application.services import ReadService
from app.modules.evidence.infrastructure.repositories import (
    SqlCostEstimateRepository,
    SqlFindingRepository,
    SqlFindingWaiverRepository,
    SqlRunRepository,
    SqlRunStepRepository,
)
from app.modules.evidence.ports.outbound import CommandResult, SandboxResult

CHECKOV = {
    "results": {
        "failed_checks": [
            {
                "check_id": "CKV_AWS_145",
                "check_name": "Ensure S3 bucket is encrypted",
                "severity": "HIGH",
                "resource": "aws_s3_bucket.invoices",
                "file_path": "storage.tf",
                "file_line_range": [4, 12],
                "check_type": "terraform",
            }
        ]
    }
}


class MalformedSandbox:
    async def run(self, plan: Any) -> SandboxResult:
        return SandboxResult(
            commands=(
                CommandResult("fmt", 0, "", "", False, 1),
                CommandResult("checkov_version", 0, "3.2.100\n", "", False, 1),
                CommandResult("checkov", 1, "not json", "", False, 1),
            )
        )


def _check(check_id: str, severity: str, resource: str, line: int = 4) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "check_name": f"Rule {check_id}",
        "severity": severity,
        "resource": resource,
        "file_path": "storage.tf",
        "file_line_range": [line, line + 8],
        "check_type": "terraform",
    }


#: Tests may swap the Checkov output for the next runs (restore ``None`` afterwards).
CHECKOV_OVERRIDE: dict[str, Any] = {"value": None}


class FakeSandbox:
    """A deterministic sandbox: the same command results for every run (unless overridden)."""

    async def run(self, plan: Any) -> SandboxResult:
        checkov = CHECKOV_OVERRIDE["value"] or CHECKOV
        return SandboxResult(
            commands=(
                CommandResult("fmt", 0, "", "", False, 1),
                CommandResult("iac_version", 0, "OpenTofu v1.9.0\n", "", False, 1),
                CommandResult("checkov_version", 0, "3.2.100\n", "", False, 1),
                CommandResult("checkov", 1, "", "", False, 1),
                CommandResult("checkov_filter", 0, json.dumps(checkov), "", False, 1),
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
                await conn.execute(sa.text("SELECT 1 FROM evidence.runs LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="evidence schema not available")


def _seed_rates() -> None:
    async def run() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with async_sessionmaker(engine)() as session, session.begin():
                await CostService(SqlSkuRepository(session)).sync_rate_cards(load_rate_cards())
        finally:
            await engine.dispose()

    asyncio.run(run())


_ARTIFACTS = tempfile.mkdtemp(prefix="evidence-artifacts-")
SETTINGS = get_settings().model_copy(
    update={
        "evidence_temporal_enabled": False,
        "evidence_sandbox_backend": "local",
        "realtime_enabled": False,
        "artifacts_dir": _ARTIFACTS,
        "r2_endpoint_url": None,
        "r2_access_key_id": None,
        "r2_secret_access_key": None,
        "s3_endpoint_url": None,
    }
)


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
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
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
                    await conn.execute(
                        sa.text(statement),
                        {"org_pattern": "evd-%", "user_pattern": "dev+evd%@octopoda.local"},
                    )
        finally:
            await engine.dispose()

    asyncio.run(purge())


# --- helpers ---------------------------------------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _sign_in(client: TestClient, tag: str = "a") -> str:
    email = f"dev+evd{tag}{uuid.uuid4().hex[:8]}@octopoda.local"
    response = client.post("/v1/auth/dev-token", json={"email": email})
    assert response.status_code == 200, response.text
    return str(response.json()["accessToken"])


def _tenant(client: TestClient) -> dict[str, Any]:
    token = _sign_in(client)
    suffix = uuid.uuid4().hex[:10]
    org = client.post(
        "/v1/orgs",
        headers=_auth(token),
        json={"name": f"Evidence {suffix}", "slug": f"evd-{suffix}"},
    )
    assert org.status_code == 201, org.text
    organization = org.json()["organization"]
    project = client.post(
        f"/v1/orgs/{organization['slug']}/projects", headers=_auth(token), json={"name": "Orders"}
    )
    assert project.status_code == 201, project.text
    architecture = client.post(
        f"/v1/projects/{project.json()['id']}/architectures",
        headers=_auth(token),
        json={"name": "orders-api", "region": "us-east-1"},
    )
    assert architecture.status_code == 201, architecture.text
    return {
        "token": token,
        "org": organization,
        "project": project.json(),
        "architecture": architecture.json(),
        "arc": architecture.json()["id"],
    }


def _apply_bucket(client: TestClient, tenant: dict[str, Any]) -> str:
    payload = {
        "baseRevision": 0,
        "source": {"component": "canvas"},
        "ops": [
            {
                "op": "component.add",
                "component": {
                    "tempId": "bucket",
                    "handle": "invoices",
                    "kind": "aws_s3_bucket",
                    "overrides": {"bucket": "invoices"},
                },
            }
        ],
    }
    headers = {**_auth(tenant["token"]), "Idempotency-Key": uuid.uuid4().hex}
    applied = client.post(f"/v1/architectures/{tenant['arc']}/change-sets", headers=headers, json=payload)
    assert applied.status_code == 200, applied.text
    versions = client.get(f"/v1/architectures/{tenant['arc']}/versions", headers=_auth(tenant["token"]))
    assert versions.status_code == 200, versions.text
    return str(versions.json()["data"][0]["id"])


def _start_run(client: TestClient, tenant: dict[str, Any], version: str, key: str | None = None):
    return client.post(
        f"/v1/architectures/{tenant['arc']}/versions/{version}/runs",
        headers={**_auth(tenant["token"]), "Idempotency-Key": key or uuid.uuid4().hex},
    )


def _wait(client: TestClient, tenant: dict[str, Any], run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = client.get(f"/v1/runs/{run_id}", headers=_auth(tenant["token"]))
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] not in {"queued", "running"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} never finished")


def _evidence_ids(architecture_id: str) -> list[str]:
    async def run() -> list[str]:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        sa.text(
                            "SELECT id::text FROM evidence.evidence WHERE architecture_id = :a "
                            "ORDER BY created_at, id"
                        ),
                        {"a": decode(architecture_id, IdPrefix.ARCHITECTURE)},
                    )
                ).all()
                return [str(row[0]) for row in rows]
        finally:
            await engine.dispose()

    return asyncio.run(run())


# --- tests -----------------------------------------------------------------------------------


def test_scan_produces_mapped_findings_and_a_cost_estimate(client: TestClient) -> None:
    tenant = _tenant(client)
    version = _apply_bucket(client, tenant)

    started = _start_run(client, tenant, version)
    assert started.status_code == 202, started.text
    run = _wait(client, tenant, started.json()["id"])

    assert run["status"] == "passed", run
    assert [step["name"] for step in run["steps"]] == [
        "render",
        "fmt",
        "checkov",
        "trivy",
        "tflint",
        "opa",
        "cost",
    ]
    assert run["summary"]["high"] == 1
    assert run["summary"]["total"] == 1

    health = client.get(
        f"/v1/projects/{tenant['project']['id']}/sync-health", headers=_auth(tenant["token"])
    ).json()
    adapters = {adapter["component"]: adapter for adapter in health["adapters"]}
    assert adapters["scanners"]["status"] in {"healthy", "degraded"}, adapters["scanners"]
    assert adapters["scanners"]["lastAttempt"]["status"] == "succeeded"
    assert adapters["scanners"]["lastAttempt"]["evidenceIds"]
    assert adapters["cost"]["lastAttempt"]["status"] in {"succeeded", "skipped"}

    findings = client.get(
        f"/v1/architectures/{tenant['arc']}/findings?version={version}",
        headers=_auth(tenant["token"]),
    )
    assert findings.status_code == 200, findings.text
    page = findings.json()
    assert len(page["data"]) == 1
    finding = page["data"][0]
    assert finding["ruleId"] == "CKV_AWS_145"
    assert finding["severity"] == "high"
    assert finding["componentId"].startswith("cmp_")
    assert page["summary"]["unmapped"] == 0

    latest = client.get(f"/v1/architectures/{tenant['arc']}/findings", headers=_auth(tenant["token"]))
    assert latest.status_code == 200
    assert latest.json()["data"][0]["id"] == finding["id"]

    estimate = client.get(
        f"/v1/architectures/{tenant['arc']}/estimate?version={version}",
        headers=_auth(tenant["token"]),
    )
    assert estimate.status_code == 200, estimate.text
    body = estimate.json()
    assert body["totalCents"] > 0
    assert sum(line["monthlyCents"] for line in body["lines"]) == body["totalCents"]
    assert body["assumptions"]["profile"] == "growth"
    assert body["priceDate"]  # the price book carries its own effective date
    latest_estimate = client.get(
        f"/v1/architectures/{tenant['arc']}/estimate", headers=_auth(tenant["token"])
    )
    assert latest_estimate.status_code == 200
    assert latest_estimate.json()["evidenceId"] == body["evidenceId"]


def test_replay_returns_the_same_run_and_rerun_appends_no_evidence(client: TestClient) -> None:
    tenant = _tenant(client)
    version = _apply_bucket(client, tenant)
    key = uuid.uuid4().hex

    first = _start_run(client, tenant, version, key=key)
    assert first.status_code == 202, first.text
    _wait(client, tenant, first.json()["id"])
    evidence_before = _evidence_ids(tenant["arc"])

    replay = _start_run(client, tenant, version, key=key)
    assert replay.status_code == 202, replay.text
    assert replay.json()["id"] == first.json()["id"]

    second = _start_run(client, tenant, version)
    assert second.status_code == 202
    finished = _wait(client, tenant, second.json()["id"])
    assert finished["status"] == "passed", finished
    assert _evidence_ids(tenant["arc"]) == evidence_before


def test_cross_tenant_and_token_scope_are_enforced(client: TestClient) -> None:
    owner = _tenant(client)
    version = _apply_bucket(client, owner)
    started = _start_run(client, owner, version)
    run_id = started.json()["id"]
    _wait(client, owner, run_id)

    stranger = _tenant(client)
    assert client.get(f"/v1/runs/{run_id}", headers=_auth(stranger["token"])).status_code == 404
    assert (
        client.get(f"/v1/architectures/{owner['arc']}/findings", headers=_auth(stranger["token"])).status_code
        == 404
    )

    read_only = client.post(
        f"/v1/orgs/{owner['org']['slug']}/tokens",
        headers=_auth(owner["token"]),
        json={"name": "read-only", "kind": "ci", "scopes": ["evidence:read"]},
    )
    assert read_only.status_code == 201, read_only.text
    token = read_only.json()["secret"]
    assert client.get(f"/v1/architectures/{owner['arc']}/findings", headers=_auth(token)).status_code == 200
    forbidden = _start_run(client, {**owner, "token": token}, version)
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "OCTO_EV_403_FORBIDDEN"


def test_a_malformed_tool_output_fails_the_run_without_findings(client: TestClient) -> None:
    tenant = _tenant(client)
    version = _apply_bucket(client, tenant)
    client.app.dependency_overrides[get_run_runner] = lambda: RunRunner(
        pipeline=lambda session: build_scan_pipeline(session, SETTINGS),
        sandbox=MalformedSandbox(),
    )
    try:
        started = _start_run(client, tenant, version)
        run = _wait(client, tenant, started.json()["id"])
    finally:
        client.app.dependency_overrides[get_run_runner] = lambda: RunRunner(
            pipeline=lambda session: build_scan_pipeline(session, SETTINGS),
            sandbox=FakeSandbox(),
        )

    assert run["status"] == "failed"
    checkov = next(step for step in run["steps"] if step["name"] == "checkov")
    assert checkov["status"] == "failed"
    health = client.get(
        f"/v1/projects/{tenant['project']['id']}/sync-health", headers=_auth(tenant["token"])
    ).json()
    scanners = next(adapter for adapter in health["adapters"] if adapter["component"] == "scanners")
    assert scanners["status"] == "error", scanners
    findings = client.get(
        f"/v1/architectures/{tenant['arc']}/findings?version={version}",
        headers=_auth(tenant["token"]),
    )
    assert findings.status_code == 200
    assert findings.json()["data"] == []


def test_unknown_version_is_404(client: TestClient) -> None:
    tenant = _tenant(client)
    response = _start_run(client, tenant, "ver_00000000000000000000000000")
    assert response.status_code == 404


class _NoArchitectures:
    async def scope(self, org_id: Any, architecture_id: Any) -> None:
        return None


def test_evidence_port_reads_findings_and_estimate(client: TestClient) -> None:
    tenant = _tenant(client)
    version = _apply_bucket(client, tenant)
    started = _start_run(client, tenant, version)
    _wait(client, tenant, started.json()["id"])

    async def read() -> tuple[list[Any], Any]:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with async_sessionmaker(engine)() as session:
                service = ReadService(
                    runs=SqlRunRepository(session),
                    steps=SqlRunStepRepository(session),
                    findings=SqlFindingRepository(session),
                    waivers=SqlFindingWaiverRepository(session),
                    costs=SqlCostEstimateRepository(session),
                    architectures=_NoArchitectures(),
                )
                org_id = decode(tenant["org"]["id"], IdPrefix.ORGANIZATION)
                arch_id = decode(tenant["arc"], IdPrefix.ARCHITECTURE)
                vers_id = decode(version, IdPrefix.VERSION)
                findings = await service.get_findings(org_id, arch_id, version_id=vers_id)
                estimate = await service.get_estimate(org_id, arch_id, version_id=vers_id)
                return findings, estimate
        finally:
            await engine.dispose()

    findings, estimate = asyncio.run(read())
    assert len(findings) == 1
    assert findings[0].component_id is not None
    assert estimate is not None
    assert estimate.total_cents > 0
    assert estimate.lines


def test_waiver_fix_impact_and_artifact_download(client: TestClient) -> None:
    tenant = _tenant(client)
    version = _apply_bucket(client, tenant)
    started = _start_run(client, tenant, version)
    run = _wait(client, tenant, started.json()["id"])
    assert run["status"] == "passed", run
    assert run["artifacts"], run

    page = client.get(
        f"/v1/architectures/{tenant['arc']}/findings?version={version}",
        headers=_auth(tenant["token"]),
    ).json()
    finding = page["data"][0]
    finding_id = finding["id"]

    waived = client.post(
        f"/v1/findings/{finding_id}/waive",
        headers=_auth(tenant["token"]),
        json={"reason": "accepted for the demo"},
    )
    assert waived.status_code == 200, waived.text
    assert waived.json()["status"] == "waived"
    assert waived.json()["waiver"]["reason"] == "accepted for the demo"

    revoked = client.delete(f"/v1/findings/{finding_id}/waiver", headers=_auth(tenant["token"]))
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "open"

    fixed = client.post(
        f"/v1/findings/{finding_id}/fix",
        headers={**_auth(tenant["token"]), "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Add a fixed bucket",
            "ops": [
                {
                    "op": "component.add",
                    "component": {
                        "tempId": "fix",
                        "handle": "fix-bucket",
                        "kind": "aws_s3_bucket",
                        "overrides": {"bucket": "fix-bucket"},
                    },
                }
            ],
        },
    )
    assert fixed.status_code == 201, fixed.text
    proposal_id = fixed.json()["proposalId"]

    impact = client.get(f"/v1/proposals/{proposal_id}/impact", headers=_auth(tenant["token"]))
    assert impact.status_code == 200, impact.text
    assert impact.json()["proposedTotalCents"] > impact.json()["currentTotalCents"]
    assert impact.json()["findingsDelta"] is None
    assert impact.json()["findingsDeltaStatus"] == "requires_scan"

    artifact = client.get(f"/v1/runs/{run['id']}/artifacts/checkov.json", headers=_auth(tenant["token"]))
    assert artifact.status_code == 200, artifact.text
    assert b"CKV_AWS_145" in artifact.content

    # The shell session, kept for replay once the sandbox is gone.
    assert "terminal.log" in {item["name"] for item in run["artifacts"]}
    log = client.get(f"/v1/runs/{run['id']}/artifacts/terminal.log", headers=_auth(tenant["token"]))
    assert log.status_code == 200, log.text
    assert log.headers["content-type"].startswith("text/plain")
    assert "$ checkov -d ." in log.text
    assert "kept as a sanitized artifact" in log.text


def _apply(client: TestClient, tenant: dict[str, Any], handle: str) -> str:
    graph = client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=_auth(tenant["token"]))
    assert graph.status_code == 200, graph.text
    payload = {
        "baseRevision": graph.json()["revision"],
        "source": {"component": "canvas"},
        "ops": [
            {
                "op": "component.add",
                "component": {
                    "tempId": handle,
                    "handle": handle,
                    "kind": "aws_s3_bucket",
                    "overrides": {"bucket": handle},
                },
            }
        ],
    }
    headers = {**_auth(tenant["token"]), "Idempotency-Key": uuid.uuid4().hex}
    applied = client.post(f"/v1/architectures/{tenant['arc']}/change-sets", headers=headers, json=payload)
    assert applied.status_code == 200, applied.text
    versions = client.get(f"/v1/architectures/{tenant['arc']}/versions", headers=_auth(tenant["token"]))
    return str(versions.json()["data"][0]["id"])


def _scan_with(client: TestClient, tenant: dict[str, Any], version: str, checks: list[Any]) -> None:
    CHECKOV_OVERRIDE["value"] = {"results": {"failed_checks": checks}}
    try:
        run = _wait(client, tenant, _start_run(client, tenant, version).json()["id"])
    finally:
        CHECKOV_OVERRIDE["value"] = None
    assert run["status"] == "passed", run


def test_findings_delta_and_version_range_pr_comment(client: TestClient) -> None:
    tenant = _tenant(client)
    headers = _auth(tenant["token"])
    v1 = _apply_bucket(client, tenant)
    _scan_with(
        client,
        tenant,
        v1,
        [
            _check("CKV_AWS_145", "HIGH", "aws_s3_bucket.invoices"),
            _check("CKV_AWS_18", "LOW", "aws_s3_bucket.invoices", 20),
        ],
    )
    v2 = _apply(client, tenant, "archive")
    _scan_with(
        client,
        tenant,
        v2,
        [
            _check("CKV_AWS_145", "HIGH", "aws_s3_bucket.invoices"),
            _check("CKV_AWS_21", "HIGH", "aws_s3_bucket.archive"),
        ],
    )

    delta = client.get(f"/v1/architectures/{tenant['arc']}/findings/delta?from=1&to={v2}", headers=headers)
    assert delta.status_code == 200, delta.text
    body = delta.json()
    assert body["complete"] is True and body["truncated"] is False
    assert (body["fromVersion"]["label"], body["toVersion"]["versionId"]) == ("v1", v2)
    assert [item["ruleId"] for item in body["new"]] == ["CKV_AWS_21"]
    assert [item["ruleId"] for item in body["fixed"]] == ["CKV_AWS_18"]
    assert body["new"][0]["componentId"] is not None
    assert body["newBySeverity"]["high"] == 1 and body["fixedBySeverity"]["low"] == 1
    assert body["unchanged"] == 1

    comment = client.get(f"/v1/architectures/{tenant['arc']}/pr-comment?from=v1&to=2", headers=headers)
    assert comment.status_code == 200, comment.text
    markdown, report = comment.json()["markdown"], comment.json()["report"]
    assert markdown.startswith("<!-- octopoda:version-range -->")
    assert "v1 → v2" in markdown
    assert "| Components added | 1 | `archive` |" in markdown
    assert "1 new (1 high) · 1 fixed · 1 unchanged" in markdown
    assert "`CKV_AWS_21`" in markdown and "**Cost**" in markdown
    assert report["verdict"] == "warn" and report["diff"]["added"] == ["archive"]
    assert report["cost"]["deltaCents"] == report["cost"]["toCents"] - report["cost"]["fromCents"]

    v3 = _apply(client, tenant, "reports")  # not scanned
    partial = client.get(f"/v1/architectures/{tenant['arc']}/pr-comment?from=2&to={v3}", headers=headers)
    assert partial.status_code == 200, partial.text
    assert partial.json()["report"]["findings"]["missing"] == ["v3"]
    assert "Not scanned yet: v3" in partial.json()["markdown"]
    assert "not estimated for v3" in partial.json()["markdown"]
    incomplete = client.get(f"/v1/architectures/{tenant['arc']}/findings/delta?from=2&to=3", headers=headers)
    assert incomplete.json()["complete"] is False and incomplete.json()["toVersion"]["scanned"] is False

    for path in ("findings/delta", "pr-comment"):
        missing = client.get(f"/v1/architectures/{tenant['arc']}/{path}?from=1&to=99", headers=headers)
        assert missing.status_code == 404, missing.text
        junk = client.get(f"/v1/architectures/{tenant['arc']}/{path}?from=ver_nope&to=1", headers=headers)
        assert junk.status_code == 404, junk.text

    other = _tenant(client)
    for path in ("findings/delta", "pr-comment"):
        foreign = client.get(
            f"/v1/architectures/{tenant['arc']}/{path}?from=1&to=2", headers=_auth(other["token"])
        )
        assert foreign.status_code == 404, foreign.text
        # another tenant's version id never resolves inside this architecture
        crossed = client.get(
            f"/v1/architectures/{other['arc']}/{path}?from={v1}&to={v2}", headers=_auth(other["token"])
        )
        assert crossed.status_code == 404, crossed.text


class _OrgHeads:
    """The sweeper's heads source limited to one org (other test modules share the database)."""

    def __init__(self, inner: Any, org_id: uuid.UUID) -> None:
        self._inner, self._org_id = inner, org_id

    async def quiet_heads(self, **kwargs: Any) -> list[Any]:
        # The tick's cap applies across orgs: a busy dev database can push this org past it.
        kwargs["limit"] = 1_000_000
        return [head for head in await self._inner.quiet_heads(**kwargs) if head.org_id == self._org_id]


def _sweep(org_public: str) -> list[str]:
    """One sweeper tick for one org with the quiet window already elapsed; runs started scans to
    completion on the fake sandbox. Returns the started run ids."""
    from datetime import timedelta  # noqa: PLC0415

    from app.modules.evidence.application.auto_scan import AutoScanSweeper  # noqa: PLC0415
    from app.shared.clock import utcnow  # noqa: PLC0415

    async def run() -> list[str]:
        engine = create_async_engine(get_settings().database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as session:
                sweeper: AutoScanSweeper = build_auto_scan_sweeper(session, SETTINGS)
                sweeper._heads = _OrgHeads(sweeper._heads, decode(org_public, IdPrefix.ORGANIZATION))
                result = await sweeper.sweep(now=utcnow() + timedelta(minutes=5))
                await session.commit()
            return [str(run.id) for run in result.started]
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _finish(run_ids: list[str]) -> None:
    async def run() -> None:
        engine = create_async_engine(get_settings().database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            runner = RunRunner(
                pipeline=lambda session: build_scan_pipeline(session, SETTINGS),
                sandbox=FakeSandbox(),
                sessions=factory,
            )
            for run_id in run_ids:
                await runner.run(uuid.UUID(run_id))
        finally:
            await engine.dispose()

    asyncio.run(run())


def _remove(client: TestClient, tenant: dict[str, Any], handle: str) -> str:
    graph = client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=_auth(tenant["token"])).json()
    target = next(c["id"] for c in graph["components"] if c["handle"] == handle)
    payload = {
        "baseRevision": graph["revision"],
        "source": {"component": "canvas"},
        "ops": [{"op": "component.remove", "targetId": target}],
    }
    headers = {**_auth(tenant["token"]), "Idempotency-Key": uuid.uuid4().hex}
    applied = client.post(f"/v1/architectures/{tenant['arc']}/change-sets", headers=headers, json=payload)
    assert applied.status_code == 200, applied.text
    versions = client.get(f"/v1/architectures/{tenant['arc']}/versions", headers=_auth(tenant["token"]))
    return str(versions.json()["data"][0]["id"])


def test_scan_policy_auto_scan_and_orphans(client: TestClient) -> None:
    tenant = _tenant(client)
    headers = _auth(tenant["token"])
    org_id = tenant["org"]["id"]
    policy_path = f"/v1/projects/{tenant['project']['id']}/scan-policy"

    default = client.get(policy_path, headers=headers)
    assert default.status_code == 200, default.text
    # on by default: a project that never saved a policy is auto-scanned
    assert default.json()["autoScan"] is True and default.json()["updatedAt"] is None

    opted_out = client.put(policy_path, headers=headers, json={"autoScan": False})
    assert opted_out.status_code == 200, opted_out.text
    assert client.get(policy_path, headers=headers).json()["autoScan"] is False

    # opted out: a new version is watched (orphans) but never scanned
    v1 = _apply_bucket(client, tenant)
    assert _sweep(org_id) == []

    enabled = client.put(policy_path, headers=headers, json={"autoScan": True})
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["autoScan"] is True and enabled.json()["quietSeconds"] == 60
    assert client.get(policy_path, headers=headers).json()["autoScan"] is True

    # the already-processed v1 is not rescanned; the next quiet head is
    assert _sweep(org_id) == []
    v2 = _apply(client, tenant, "archive")
    v3 = _remove(client, tenant, "invoices")  # v2 is superseded before it goes quiet
    started = _sweep(org_id)
    assert len(started) == 1
    run = client.get(f"/v1/runs/{_public_run(started[0])}", headers=headers).json()
    assert (run["versionId"], run["trigger"], run["status"]) == (v3, "version.created", "queued")
    assert _sweep(org_id) == []  # same head, already started

    # a newer head waits while the architecture has a scan queued, then starts
    v4 = _apply(client, tenant, "reports")
    assert _sweep(org_id) == []
    _finish(started)
    retried = _sweep(org_id)
    assert len(retried) == 1
    assert client.get(f"/v1/runs/{_public_run(retried[0])}", headers=headers).json()["versionId"] == v4
    _finish(retried)
    assert v2 not in {v3, v4}

    # orphans: scan v1 by hand, then the removal (v3 onwards) orphans the invoices finding
    manual = _wait(client, tenant, _start_run(client, tenant, v1).json()["id"])
    assert manual["status"] == "passed"
    page = client.get(f"/v1/architectures/{tenant['arc']}/findings?version={v1}", headers=headers).json()
    assert page["data"] and page["data"][0]["orphanedAt"] is None
    v5 = _apply(client, tenant, "logs")
    assert _sweep(org_id)  # new head: marks orphans (and scans v5)
    page = client.get(f"/v1/architectures/{tenant['arc']}/findings?version={v1}", headers=headers).json()
    assert page["data"][0]["orphanedAt"] is not None
    assert page["summary"]["orphaned"] == 1
    assert v5

    other = _tenant(client)
    assert client.put(policy_path, headers=_auth(other["token"]), json={"autoScan": True}).status_code == 404


def _public_run(run_id: str) -> str:
    from app.core.ids import encode  # noqa: PLC0415

    return encode(IdPrefix.RUN, uuid.UUID(run_id))
