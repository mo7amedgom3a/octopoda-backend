"""Mocked repository sync against a real Postgres.

The mock source serves ``examples/orders-infra`` as ``octopoda-examples/orders-infra``. The
sandbox is a deterministic fake: canned scanner output plus the fixture ``plan.json`` as the
``terraform show -json`` result, so the test does not need Checkov or a provider cache. A real
local run is exercised by ``tests/unit/test_git_repo_sync.py::test_local_plan_*`` when Terraform and
the plugin cache exist.
"""

import asyncio
import json
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import (
    build_audit_port,
    build_import_accept_port,
    build_plan_importer,
    build_proposal_impact_service,
    build_scan_pipeline,
    build_sync_port,
    build_version_linker,
    build_warehouse_port,
    get_repo_sync_runner,
)
from app.core.config import get_settings
from app.main import create_app
from app.modules.cost.application.rate_cards import load_rate_cards
from app.modules.cost.application.services import CostService
from app.modules.cost.infrastructure.repositories import SqlSkuRepository
from app.modules.evidence.application.source_scan import OVERRIDE_FILE, SourceScanner
from app.modules.evidence.ports.outbound import CommandResult, SandboxResult, ScanPlan
from app.modules.git_integration.adapters.evidence_adapter import EvidenceCostReader, EvidenceRepoScanner
from app.modules.git_integration.adapters.terraform_adapter import TerraformPlanImporter
from app.modules.git_integration.adapters.warehouse_adapter import (
    WarehouseImportApplier,
    WarehouseRepoGraphReader,
)
from app.modules.git_integration.application.runner import RepoSyncRunner
from app.modules.git_integration.infrastructure.mock_source import MockRepoSource
from app.modules.git_integration.infrastructure.repositories import SqlGitStore

PLAN = (Path(__file__).resolve().parents[2] / "examples" / "orders-infra" / "plan.json").read_text()
REPO = "octopoda-examples/orders-infra"
PREFIX = "gsync-"
EMAIL = "dev+gsync"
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


class FakeRepoSandbox:
    """Canned scanners + a canned plan. Records what it was handed."""

    def __init__(self, *, plan_ok: bool = True) -> None:
        self.plan_ok = plan_ok
        self.plan = PLAN  # the `terraform show -json` a test can change ("an edit in git")
        self.seen: list[ScanPlan] = []

    async def run(self, plan: ScanPlan) -> SandboxResult:
        self.seen.append(plan)
        commands = [
            CommandResult("fmt", 0, "", "", False, 1),
            CommandResult("iac_version", 0, "Terraform v1.17.1\n", "", False, 1),
            CommandResult("checkov_version", 0, "3.2.100\n", "", False, 1),
            CommandResult("checkov", 1, "", "", False, 1),
            CommandResult("checkov_filter", 0, json.dumps(CHECKOV), "", False, 1),
            CommandResult("trivy", 0, '{"Results": []}', "", False, 1),
            CommandResult("tflint", 0, '{"issues": []}', "", False, 1),
            CommandResult("plan_override", 0, "", "", False, 1),
            CommandResult("plan_init", 0, "Terraform has been successfully initialized!", "", False, 1),
        ]
        if self.plan_ok:
            commands += [
                CommandResult("plan_plan", 0, "Plan: 25 to add", "", False, 1),
                CommandResult("plan_show", 0, self.plan, "", False, 1),
            ]
        else:
            commands.append(CommandResult("plan_plan", 1, "", "Error: Unsupported block type", False, 1))
        return SandboxResult(commands=tuple(commands))


SETTINGS = get_settings().model_copy(
    update={
        "evidence_temporal_enabled": False,
        "terraform_temporal_enabled": False,
        "agents_runtime": "mock",  # onboarding's agent runs never call a model here
        "agents_durable": False,
        "realtime_enabled": False,
        "artifacts_dir": tempfile.mkdtemp(prefix="git-artifacts-"),
        "r2_endpoint_url": None,
        "r2_access_key_id": None,
        "r2_secret_access_key": None,
        "s3_endpoint_url": None,
    }
)
SANDBOX = FakeRepoSandbox()
#: A writable copy of the fixture: a test edits a file to make a new commit.
REPOS = Path(tempfile.mkdtemp(prefix="git-repos-"))
shutil.copytree(Path(__file__).resolve().parents[2] / "examples" / "orders-infra", REPOS / "orders-infra")


def runner_with(sandbox: FakeRepoSandbox) -> RepoSyncRunner:
    return RepoSyncRunner(
        sources={"mock": MockRepoSource(REPOS)},
        scanner=EvidenceRepoScanner(
            SourceScanner(
                pipeline=lambda session: build_scan_pipeline(session, SETTINGS),
                sandbox=sandbox,
                backend="local",
                plugin_dir=None,
            )
        ),
        importer=TerraformPlanImporter(build_plan_importer(SETTINGS)),
        store=SqlGitStore,
        graphs=lambda session: WarehouseRepoGraphReader(build_warehouse_port(session, SETTINGS)),
        costs=lambda session: EvidenceCostReader(build_proposal_impact_service(session, SETTINGS)),
        sync=build_sync_port,
        audit=build_audit_port,
        applier=lambda session: WarehouseImportApplier(build_import_accept_port(session, SETTINGS)),
        versions=lambda session: build_version_linker(session, SETTINGS),
    )


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT architecture_id FROM git.repositories LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="git schema (migration 0008) not available")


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
    app.dependency_overrides[get_repo_sync_runner] = lambda: runner_with(SANDBOX)
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        tables = (
            "git.onboardings",
            "agents.tool_calls",
            "agents.llm_calls",
            "agents.runs",
            "agents.messages",
            "agents.sessions",
            "git.sync_links",
            "git.ci_syncs",
            "git.repositories",
            "evidence.version_watch",
            "evidence.scan_policies",
            "evidence.cost_lines",
            "evidence.cost_estimates",
            "evidence.evidence_targets",
            "evidence.findings",
            "evidence.evidence",
            "evidence.run_steps",
            "evidence.runs",
            "terraform.import_jobs",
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


def _tenant(client: TestClient) -> dict[str, Any]:
    email = f"{EMAIL}{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    slug = f"{PREFIX}{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "Git tenant", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{slug}/projects", headers=headers, json={"name": "Orders"}).json()
    arc = client.post(
        f"/v1/projects/{project['id']}/architectures",
        headers=headers,
        json={"name": "orders-infra", "region": "us-east-1"},
    ).json()
    return {"headers": headers, "org": org, "project": project, "arc": arc["id"], "slug": arc["slug"]}


def _connect(client: TestClient, tenant: dict[str, Any], full_name: str = REPO) -> Any:
    return client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository",
        headers=tenant["headers"],
        json={"provider": "mock", "fullName": full_name, "branch": "main"},
    )


def _sync(client: TestClient, tenant: dict[str, Any], key: str | None = None) -> Any:
    return client.post(
        f"/v1/architectures/{tenant['arc']}/git/syncs",
        headers={**tenant["headers"], "Idempotency-Key": key or uuid.uuid4().hex},
        json={},
    )


def _wait(client: TestClient, tenant: dict[str, Any], sync_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = client.get(
            f"/v1/orgs/{tenant['org']['slug']}/git/syncs/{sync_id}", headers=tenant["headers"]
        ).json()
        if body.get("status") in {"succeeded", "failed"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"sync did not finish: {body}")


# --- tests -----------------------------------------------------------------------------------


def test_sources_list_the_fixture_repositories(client: TestClient) -> None:
    tenant = _tenant(client)
    providers = client.get("/v1/git/sources", headers=tenant["headers"]).json()["providers"]
    assert REPO in providers["mock"]


def test_binding_rules(client: TestClient) -> None:
    tenant = _tenant(client)
    assert _connect(client, tenant, "octopoda-examples/nope").status_code == 422
    created = _connect(client, tenant)
    assert created.status_code == 201, created.text
    assert created.json()["fullName"] == REPO
    assert _connect(client, tenant).status_code == 409
    assert (
        client.get(f"/v1/architectures/{tenant['arc']}/git/repository", headers=tenant["headers"]).status_code
        == 200
    )
    assert (
        client.delete(
            f"/v1/architectures/{tenant['arc']}/git/repository", headers=tenant["headers"]
        ).status_code
        == 204
    )
    assert (
        client.get(f"/v1/architectures/{tenant['arc']}/git/repository", headers=tenant["headers"]).status_code
        == 404
    )
    assert _sync(client, tenant).status_code == 404
    assert _connect(client, tenant).status_code == 201  # reconnect after disconnect


def test_sync_scans_plans_and_imports_a_proposal(client: TestClient) -> None:
    tenant = _tenant(client)
    assert _connect(client, tenant).status_code == 201
    key = uuid.uuid4().hex
    started = _sync(client, tenant, key)
    assert started.status_code == 202, started.text
    sync_id = started.json()["id"]
    body = _wait(client, tenant, sync_id)

    assert body["status"] == "succeeded", body["report"].get("error")
    report = body["report"]
    assert report["repository"]["fullName"] == REPO and len(body["commitSha"]) == 40
    assert report["plan"]["summary"] == {"add": 25, "change": 0, "destroy": 0}
    assert report["import"]["coverage"] == {"supported": 23, "generic": 1, "total": 24}
    assert report["import"]["proposalId"].startswith("prp_")
    assert report["findings"]["summary"]["high"] == 1
    assert len(report["diff"]["added"]) > 10 and report["diff"]["removed"] == []
    assert "cost" in report, report.get("notes")
    assert report["cost"]["proposedCents"] >= report["cost"]["currentCents"]
    assert body["verdict"] == "warn"  # a high finding and a generic type

    # The sandbox got the repo files, not the override; the plan runs after the scanners.
    plan = SANDBOX.seen[-1]
    assert "storage.tf" in plan.files and OVERRIDE_FILE not in plan.files
    ids = [command.id for command in plan.commands]
    assert ids.index("checkov") < ids.index("plan_override") < ids.index("plan_show")

    # Replay returns the same sync; a different body would be a 409.
    assert _sync(client, tenant, key).json()["id"] == sync_id

    comment = client.get(
        f"/v1/orgs/{tenant['org']['slug']}/git/syncs/{sync_id}/comment", headers=tenant["headers"]
    ).json()["markdown"]
    assert "Octopoda" in comment and "23/24 mapped" in comment and "CKV_AWS_145" in comment
    assert report["import"]["proposalId"] in comment
    assert "000000000000" not in comment

    proposal = client.get(f"/v1/proposals/{report['import']['proposalId']}", headers=tenant["headers"])
    assert proposal.status_code == 200

    health = client.get(
        f"/v1/projects/{tenant['project']['id']}/sync-health", headers=tenant["headers"]
    ).json()
    git = next(a for a in health["adapters"] if a["component"] == "github")
    assert git["status"] == "degraded" and git["lastAttempt"]["status"] == "succeeded"

    actions = {
        e["action"]
        for e in client.get(f"/v1/orgs/{tenant['org']['slug']}/audit", headers=tenant["headers"]).json()[
            "data"
        ]
    }
    assert {"git.repository_connected", "git.sync_started", "git.sync_finished", "import.finished"} <= actions

    history = client.get(f"/v1/architectures/{tenant['arc']}/git/syncs", headers=tenant["headers"]).json()
    assert [item["id"] for item in history["data"]] == [sync_id]


def _onboarded(client: TestClient, tenant: dict[str, Any]) -> dict[str, Any]:
    deadline = time.monotonic() + 240  # the assessment scans head and proposal in the sandbox
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = client.get(
            f"/v1/architectures/{tenant['arc']}/git/onboarding", headers=tenant["headers"]
        ).json()
        if body.get("status") in {"succeeded", "failed", "waiting"}:
            return body
        time.sleep(0.1)
    raise AssertionError(f"onboarding did not finish: {body}")


def test_onboarding_a_terraform_repository_imports_then_assesses(client: TestClient) -> None:
    tenant = _tenant(client)
    url = f"/v1/architectures/{tenant['arc']}/git/onboarding"
    assert client.get(url, headers=tenant["headers"]).status_code == 404  # unbound: none yet
    assert _connect(client, tenant).status_code == 201
    key = uuid.uuid4().hex
    started = client.post(url, headers={**tenant["headers"], "Idempotency-Key": key})
    assert started.status_code == 202, started.text
    assert started.json()["id"].startswith("onb_")
    # a replay (or a second click while it runs) returns the same onboarding
    again = client.post(url, headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex})
    assert again.json()["id"] == started.json()["id"]

    body = _onboarded(client, tenant)
    assert body["status"] == "succeeded", body["report"].get("error")
    assert body["path"] == "import"
    assert body["inventory"]["hasTerraform"] is True
    assert body["syncId"].startswith("job_") and body["proposalId"].startswith("prp_")
    report = body["report"]
    assert report["sync"]["coverage"] == {"supported": 23, "generic": 1, "total": 24}
    assert report["sync"]["autoApply"]["status"] == "held"  # the first import waits for a person
    assert report["proposal"] == {"id": body["proposalId"]}
    steps = [step["step"] for step in report["steps"]]
    assert steps[:3] == ["snapshot", "detect", "import"] and steps[-1] == "report"
    # the assessment ran as the person (or says why it could not: no model, no sandbox here)
    assert "review" in report["assessment"] or "skipped" in report["assessment"]
    assert "architecture" not in report
    assert "git.onboarding_started" in _audit_actions(client, tenant)

    # nothing was applied: the import proposal is still open for a person to accept
    proposal = client.get(f"/v1/proposals/{body['proposalId']}", headers=tenant["headers"]).json()
    assert proposal["status"] == "open"


def test_two_way_sync_state_settings_and_push_now(client: TestClient) -> None:
    tenant = _tenant(client)
    created = _connect(client, tenant).json()
    assert created["managedPath"] == "octopoda" and created["autoPush"] and created["autoApply"]
    assert created["syncBranch"].startswith("octopoda/sync/")
    state_url = f"/v1/architectures/{tenant['arc']}/git/state"

    before = client.get(state_url, headers=tenant["headers"]).json()
    assert before["state"] == "unlinked" and before["lastImportedSha"] is None

    # A sync of the default branch moves the import cursor (the repository was read up to it).
    body = _wait(client, tenant, _sync(client, tenant).json()["id"])
    assert body["status"] == "succeeded", body["report"].get("error")
    assert body["report"]["import"]["root"] == "." and body["report"]["roots"] == [
        {"name": "hand", "root": "."}
    ]
    after = client.get(state_url, headers=tenant["headers"]).json()
    assert after["lastImportedSha"] == body["commitSha"]
    # The first import of a binding waits for a person: git holds a change the platform does not.
    assert after["state"] == "git_ahead"
    assert after["autoApply"]["status"] == "held" and after["autoApply"]["reason"] == "first-import"

    url = f"/v1/architectures/{tenant['arc']}/git/repository"
    changed = client.patch(
        url, headers=tenant["headers"], json={"autoApply": False, "managedPath": "platform/"}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["autoApply"] is False and changed.json()["managedPath"] == "platform"
    for bad in (".", "../x", "/"):
        response = client.patch(url, headers=tenant["headers"], json={"managedPath": bad})
        assert response.status_code == 422, (bad, response.text)
    assert client.patch(url, headers=tenant["headers"], json={"unknown": 1}).status_code == 422

    pushed = client.post(f"/v1/architectures/{tenant['arc']}/git/exports", headers=tenant["headers"])
    assert pushed.status_code == 202, pushed.text
    assert pushed.json()["status"] == "queued"

    actions = {
        e["action"]
        for e in client.get(f"/v1/orgs/{tenant['org']['slug']}/audit", headers=tenant["headers"]).json()[
            "data"
        ]
    }
    assert "git.sync_settings_changed" in actions


def _edit_in_git(memory_size: int) -> None:
    """A new commit (a file changed) whose plan sets the lambda's memory to ``memory_size``."""
    app = REPOS / "orders-infra" / "app.tf"
    app.write_text(app.read_text() + f"\n# memory {memory_size}\n")
    plan = json.loads(PLAN)
    for change in plan["resource_changes"]:
        if change["address"] == "aws_lambda_function.orders":
            change["change"]["after"]["memory_size"] = memory_size
    SANDBOX.plan = json.dumps(plan)


def _lambda(client: TestClient, tenant: dict[str, Any]) -> tuple[dict[str, Any], int]:
    graph = client.get(f"/v1/architectures/{tenant['arc']}/graph", headers=tenant["headers"]).json()
    found = [c for c in graph["components"] if c["kind"] == "aws_lambda_function"]
    assert len(found) == 1, [c["kind"] for c in graph["components"]]
    return found[0], graph["revision"]


def _audit_actions(client: TestClient, tenant: dict[str, Any]) -> set[str]:
    url = f"/v1/orgs/{tenant['org']['slug']}/audit"
    return {e["action"] for e in client.get(url, headers=tenant["headers"]).json()["data"]}


def _platform_sets_memory(client: TestClient, tenant: dict[str, Any], component_id: str, value: int) -> None:
    submitted = client.post(
        f"/v1/architectures/{tenant['arc']}/change-sets",
        headers={**tenant["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "baseRevision": _lambda(client, tenant)[1],
            "source": {"component": "canvas"},
            "ops": [
                {
                    "op": "component.update",
                    "targetId": component_id,
                    "path": "/overrides/memory_size",
                    "value": value,
                }
            ],
        },
    )
    assert submitted.status_code == 200, submitted.text


def test_a_clean_merge_is_applied_and_an_overlap_is_a_conflict(client: TestClient) -> None:
    tenant = _tenant(client)
    assert _connect(client, tenant).status_code == 201
    state_url = f"/v1/architectures/{tenant['arc']}/git/state"
    original = (REPOS / "orders-infra" / "app.tf").read_text()
    try:
        # 1. The first import of a binding waits for a person.
        first = _wait(client, tenant, _sync(client, tenant).json()["id"])
        assert first["status"] == "succeeded", first["report"].get("error")
        assert first["report"]["autoApply"]["status"] == "held"
        assert first["report"]["autoApply"]["reason"] == "first-import"
        assert client.get(state_url, headers=tenant["headers"]).json()["state"] == "git_ahead"
        proposal = first["report"]["import"]["proposalId"]
        accepted = client.post(f"/v1/proposals/{proposal}/accept", headers=tenant["headers"])
        assert accepted.status_code == 200, accepted.text

        # 2. Nothing changed in git: the reconcile is empty, nothing to apply.
        again = _wait(client, tenant, _sync(client, tenant).json()["id"])
        assert again["status"] == "succeeded", again["report"].get("error")
        assert again["report"]["inSync"] is True, again["report"]["import"]
        assert "autoApply" not in again["report"]

        # 3. A clean edit in git is applied as the system, and the version remembers the commit.
        component, _revision = _lambda(client, tenant)
        assert component["overrides"].get("memory_size") == 1024
        _edit_in_git(2048)
        clean = _wait(client, tenant, _sync(client, tenant).json()["id"])
        assert clean["status"] == "succeeded", clean["report"].get("error")
        applied = clean["report"]["autoApply"]
        assert applied["status"] == "applied", applied
        assert clean["report"]["import"]["reconcile"]["updated"] == 1
        component, _revision = _lambda(client, tenant)
        assert component["overrides"]["memory_size"] == 2048
        versions = client.get(f"/v1/architectures/{tenant['arc']}/versions", headers=tenant["headers"]).json()
        newest = versions["data"][0]
        assert newest["id"] == applied["versions"][0]
        assert newest["sourceCommit"] == clean["commitSha"]
        state = client.get(state_url, headers=tenant["headers"]).json()
        assert state["state"] == "in_sync", state
        proposal_body = client.get(
            f"/v1/proposals/{applied['proposals'][0]}", headers=tenant["headers"]
        ).json()
        assert proposal_body["status"] == "accepted"

        # 4. The platform changes the memory; git changes it too: a conflict, never merged.
        _platform_sets_memory(client, tenant, component["id"], 512)
        _edit_in_git(4096)
        clash = _wait(client, tenant, _sync(client, tenant).json()["id"])
        assert clash["status"] == "succeeded", clash["report"].get("error")
        assert clash["report"]["autoApply"]["status"] == "conflict", clash["report"]["autoApply"]
        assert any("memory_size" in path for path in clash["report"]["autoApply"]["paths"])
        assert _lambda(client, tenant)[0]["overrides"]["memory_size"] == 512  # the platform's stays
        pending = clash["report"]["import"]["proposalId"]
        assert client.get(f"/v1/proposals/{pending}", headers=tenant["headers"]).json()["status"] == "open"
        assert client.get(state_url, headers=tenant["headers"]).json()["state"] == "diverged"

        assert "git.auto_applied" in _audit_actions(client, tenant)
    finally:
        SANDBOX.plan = PLAN
        (REPOS / "orders-infra" / "app.tf").write_text(original)


def test_a_failed_plan_keeps_the_findings_and_fails_the_sync(client: TestClient) -> None:
    tenant = _tenant(client)
    assert _connect(client, tenant).status_code == 201
    client.app.dependency_overrides[get_repo_sync_runner] = lambda: runner_with(
        FakeRepoSandbox(plan_ok=False)
    )
    try:
        body = _wait(client, tenant, _sync(client, tenant).json()["id"])
    finally:
        client.app.dependency_overrides[get_repo_sync_runner] = lambda: runner_with(SANDBOX)
    assert body["status"] == "failed" and body["verdict"] == "fail"
    assert body["report"]["error"]["step"] == "plan"
    assert "Unsupported block type" in body["report"]["error"]["message"]
    assert body["report"]["findings"]["summary"]["high"] == 1
    assert "import" not in body["report"]
    comment = client.get(
        f"/v1/orgs/{tenant['org']['slug']}/git/syncs/{body['id']}/comment", headers=tenant["headers"]
    ).json()["markdown"]
    assert "Sync failed" in comment
    health = client.get(
        f"/v1/projects/{tenant['project']['id']}/sync-health", headers=tenant["headers"]
    ).json()
    assert next(a for a in health["adapters"] if a["component"] == "github")["status"] == "error"


def test_authorization_and_tenancy(client: TestClient) -> None:
    tenant = _tenant(client)
    other = _tenant(client)
    assert (
        client.post(
            f"/v1/architectures/{tenant['arc']}/git/repository",
            headers=other["headers"],
            json={"fullName": REPO},
        ).status_code
        == 404
    )
    created = client.post(
        f"/v1/orgs/{tenant['org']['slug']}/tokens",
        headers=tenant["headers"],
        json={"name": "reader", "kind": "ci", "scopes": ["arch:read"]},
    ).json()
    reader = {"Authorization": f"Bearer {created['secret']}"}
    assert (
        client.post(
            f"/v1/architectures/{tenant['arc']}/git/repository", headers=reader, json={"fullName": REPO}
        ).status_code
        == 403
    )
    assert _connect(client, tenant).status_code == 201
    started = _sync(client, tenant).json()
    _wait(client, tenant, started["id"])
    assert (
        client.get(
            f"/v1/orgs/{other['org']['slug']}/git/syncs/{started['id']}", headers=other["headers"]
        ).status_code
        == 404
    )
    assert (
        client.get(f"/v1/orgs/{tenant['org']['slug']}/git/syncs/{started['id']}", headers=reader).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/architectures/{tenant['arc']}/git/syncs",
            headers={**reader, "Idempotency-Key": uuid.uuid4().hex},
            json={},
        ).status_code
        == 403
    )
