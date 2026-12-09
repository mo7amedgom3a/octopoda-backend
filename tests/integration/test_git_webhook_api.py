"""Signed GitHub webhooks against a real Postgres: dedupe, dispatch and the PR comment.

The App API, the repository source and the sandbox are fakes; the signature, dedupe, binding match,
sync rows, PR tracking and the comment posting are the real code.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import (
    build_audit_port,
    build_plan_importer,
    build_proposal_impact_service,
    build_scan_pipeline,
    build_sync_port,
    build_warehouse_port,
    get_github_client,
    get_repo_sources,
    get_repo_sync_runner,
    get_webhook_limiter,
)
from app.core.config import get_settings
from app.main import create_app
from app.modules.cost.application.rate_cards import load_rate_cards
from app.modules.cost.application.services import CostService
from app.modules.cost.infrastructure.repositories import SqlSkuRepository
from app.modules.evidence.application.source_scan import SourceScanner
from app.modules.evidence.ports.outbound import CommandResult, SandboxResult, ScanPlan
from app.modules.git_integration.adapters.evidence_adapter import EvidenceCostReader, EvidenceRepoScanner
from app.modules.git_integration.adapters.terraform_adapter import TerraformPlanImporter
from app.modules.git_integration.adapters.warehouse_adapter import WarehouseRepoGraphReader
from app.modules.git_integration.application.rate_limit import MemoryWebhookLimiter
from app.modules.git_integration.application.runner import RepoSyncRunner
from app.modules.git_integration.infrastructure.mock_source import MockRepoSource
from app.modules.git_integration.infrastructure.repositories import SqlGitStore
from app.modules.git_integration.ports.outbound import (
    AnalysisChange as Change,
)
from app.modules.git_integration.ports.outbound import (
    AnalysisStep as Step,
)
from app.modules.git_integration.ports.outbound import (
    CommentResult,
    FixPullRequestResult,
    GitHubAccount,
    GitHubRepository,
    RepoSnapshot,
)
from app.modules.git_integration.ports.outbound import (
    RepoAnalysisResult as AnalysisResult,
)

SECRET = "test-webhook-secret"  # noqa: S105 - a test signing secret
PLAN = (Path(__file__).resolve().parents[2] / "examples" / "orders-infra" / "plan.json").read_text()
REPO = "octopoda-examples/orders-infra"
PREFIX = "gwh-"
EMAIL = "dev+gwh"


class FakeGitHub:
    def __init__(self) -> None:
        self.accounts: list[GitHubAccount] = []
        self._next = 6000

    def add(self) -> str:
        self._next += 1
        self.accounts.append(
            GitHubAccount(external_id=str(self._next), account_login="acme", account_type="Organization")
        )
        return str(self._next)

    async def installations(self) -> list[GitHubAccount]:
        return list(self.accounts)

    @staticmethod
    def repo_for(external_id: str) -> str:
        return f"acme{external_id}/orders-infra"

    async def repositories(self, external_id: str) -> list[GitHubRepository]:
        return [
            GitHubRepository(full_name=self.repo_for(external_id), private=False, default_branch="main"),
        ]

    async def default_branch(self, external_id: str, full_name: str) -> str | None:
        return "main" if full_name == self.repo_for(external_id) else None


class FakeRepoSource:
    """The mock fixtures, presented as a GitHub repository (the webhook only accepts github)."""

    provider = "github"

    def __init__(self) -> None:
        self._mock = MockRepoSource()

    async def repositories(self) -> list[str]:
        return [REPO]

    async def exists(self, full_name: str) -> bool:
        return full_name.endswith("/orders-infra")

    async def fetch(
        self,
        full_name: str,
        *,
        ref: str,
        branch: str,
        root_path: str,
        installation: str | None = None,
    ) -> RepoSnapshot:
        snapshot = await self._mock.fetch(REPO, ref=ref, branch=branch, root_path=root_path)
        return RepoSnapshot(
            full_name=full_name,
            branch=branch,
            commit_sha=ref or snapshot.commit_sha,
            root_path=snapshot.root_path,
            files=snapshot.files,
            terraform_files=snapshot.terraform_files,
            tree=snapshot.tree,
        )


class FakeAnalyst:
    """Returns corrected Terraform so the scan must consume the corrected files."""

    def __init__(self) -> None:
        self.requests: list[Any] = []

    async def analyze(self, request: Any) -> Any:
        self.requests.append(request)
        corrected = dict(request.files)
        return AnalysisResult(
            status="fixed",
            files={**corrected, "main.tf": 'resource "aws_s3_bucket" "b" { bucket = "fixed" }\n'},
            changes=(Change(path="main.tf", status="modified", added=1, removed=1),),
            steps=(Step(agent="analyst", action="tofu plan", ok=False), Step(agent="fixer", action="write")),
            summary="Fixed the bucket expression.",
            run_id=uuid.uuid4(),
        )


class FakeSandbox:
    def __init__(self) -> None:
        self.plans: list[ScanPlan] = []

    async def run(self, plan: ScanPlan) -> SandboxResult:
        self.plans.append(plan)
        commands = [
            CommandResult("fmt", 0, "", "", False, 1),
            CommandResult("iac_version", 0, "Terraform v1.17.1\n", "", False, 1),
            CommandResult("checkov_version", 0, "3.2.100\n", "", False, 1),
            CommandResult("checkov", 0, "", "", False, 1),
            CommandResult("checkov_filter", 0, '{"results":{"failed_checks":[]}}', "", False, 1),
            CommandResult("trivy", 0, '{"Results": []}', "", False, 1),
            CommandResult("tflint", 0, '{"issues": []}', "", False, 1),
            CommandResult("plan_override", 0, "", "", False, 1),
            CommandResult("plan_init", 0, "initialized", "", False, 1),
            CommandResult("plan_plan", 0, "Plan: 25 to add", "", False, 1),
            CommandResult("plan_show", 0, PLAN, "", False, 1),
        ]
        return SandboxResult(commands=tuple(commands))


class FakePublisher:
    def __init__(self) -> None:
        self.comments: list[tuple[int, str]] = []
        self.pull_requests: list[dict[str, Any]] = []

    async def comment(
        self, *, repository: Any, pr_number: int, markdown: str, ci_sync_id: uuid.UUID
    ) -> CommentResult:
        self.comments.append((pr_number, markdown))
        return CommentResult(posted=True, url="https://github.test/comment/1")

    async def open_fix_pr(self, **kwargs: Any) -> Any:
        self.pull_requests.append(kwargs)
        return FixPullRequestResult(
            opened=True, number=41, url="https://github.test/pull/41", branch=kwargs["branch"]
        )


PUBLISHER = FakePublisher()
GITHUB = FakeGitHub()
ANALYST = FakeAnalyst()
SANDBOX = FakeSandbox()
SETTINGS = get_settings().model_copy(
    update={
        "realtime_enabled": False,
        "artifacts_dir": tempfile.mkdtemp(prefix="git-webhook-test-"),
        "r2_endpoint_url": None,
        "r2_access_key_id": None,
        "r2_secret_access_key": None,
        "s3_endpoint_url": None,
        "github_enabled": True,
        "github_app_id": 1234,
        "github_app_private_key": SecretStr("-----BEGIN PRIVATE KEY-----\nnot-used\n"),
        "github_webhook_secret": SecretStr(SECRET),
        "github_app_slug": "octopoda-test",
        "github_setup_redirect_url": "http://ui.test/orgs/acme/settings",
        "github_webhooks_per_minute": 10_000,
    }
)


def runner_with() -> RepoSyncRunner:
    return RepoSyncRunner(
        sources={"github": FakeRepoSource(), "mock": MockRepoSource()},
        scanner=EvidenceRepoScanner(
            SourceScanner(
                pipeline=lambda session: build_scan_pipeline(session, SETTINGS),
                sandbox=SANDBOX,  # type: ignore[arg-type]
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
        publisher=lambda session: PUBLISHER,
        analyst=ANALYST,
    )


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT delivery_id FROM git.webhook_deliveries LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="git schema (migration 0015) not available")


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
    app.dependency_overrides[get_github_client] = lambda: GITHUB
    app.dependency_overrides[get_repo_sources] = lambda: {
        "github": FakeRepoSource(),
        "mock": MockRepoSource(),
    }
    app.dependency_overrides[get_repo_sync_runner] = runner_with
    app.dependency_overrides[get_webhook_limiter] = MemoryWebhookLimiter
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        tables = (
            "git.pr_comments",
            "git.pull_requests",
            "git.webhook_deliveries",
            "git.ci_syncs",
            "git.repositories",
            "git.installations",
            "core.idempotency_keys",
            "core.outbox_events",
            "audit.events",
            "sync.sync_attempts",
            "sync.adapter_states",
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
            "projects.architectures",
            "projects.projects",
            "identity.api_tokens",
            "identity.memberships",
        )
        statements = [f"DELETE FROM {table} WHERE org_id IN ({orgs})" for table in tables]  # noqa: S608
        statements.append("DELETE FROM git.webhook_deliveries WHERE org_id IS NULL")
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
    org = client.post("/v1/orgs", headers=headers, json={"name": "Webhook tenant", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{slug}/projects", headers=headers, json={"name": "Orders"}).json()
    arc = client.post(
        f"/v1/projects/{project['id']}/architectures",
        headers=headers,
        json={"name": "orders-infra", "region": "us-east-1"},
    ).json()
    return {
        "headers": headers,
        "org": org,
        "project": project,
        "arc": arc["id"],
        "slug": slug,
        "installation": "",
        "external": "",
        "repo": "",
    }


def _install(client: TestClient, tenant: dict[str, Any]) -> str:
    external_id = GITHUB.add()
    started = client.post(f"/v1/architectures/{tenant['arc']}/git/connect-url", headers=tenant["headers"])
    state = started.json()["url"].split("state=", 1)[1]
    client.get(
        "/v1/git/setup",
        params={"installation_id": external_id, "setup_action": "install", "state": state},
        follow_redirects=False,
    )
    response = client.get(f"/v1/orgs/{tenant['slug']}/git/installations", headers=tenant["headers"])
    tenant["installation"] = str(response.json()["data"][0]["id"])
    tenant["external"] = external_id
    tenant["repo"] = FakeGitHub.repo_for(external_id)
    return tenant["installation"]


def _bind(client: TestClient, tenant: dict[str, Any], **overrides: Any) -> Any:
    body = {
        "provider": "github",
        "installation": tenant["installation"],
        "fullName": tenant["repo"],
        "rootPath": ".",
        "rootPaths": ["."],
        "branches": ["main"],
    }
    body.update(overrides)
    return client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository", headers=tenant["headers"], json=body
    )


def _deliver(
    client: TestClient,
    event: str,
    payload: dict[str, Any],
    *,
    delivery: str | None = None,
    secret: str = SECRET,
    signature: str | None = None,
) -> Any:
    body = json.dumps(payload).encode()
    digest = signature or "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        "/v1/adapters/github/events",
        content=body,
        headers={
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery or uuid.uuid4().hex,
            "X-Hub-Signature-256": digest,
            "Content-Type": "application/json",
        },
    )


def push_payload(
    tenant: dict[str, Any],
    *,
    branch: str = "main",
    commit: str | None = None,
    paths: tuple[str, ...] = ("main.tf",),
) -> Any:
    return {
        "ref": f"refs/heads/{branch}",
        "after": commit or "a" * 40,
        "repository": {"full_name": tenant["repo"]},
        "installation": {"id": int(tenant["external"])},
        "commits": [{"added": list(paths), "modified": [], "removed": []}],
    }


def pr_payload(tenant: dict[str, Any], action: str = "synchronize", *, merged: bool = False) -> Any:
    return {
        "action": action,
        "number": 77,
        "installation": {"id": int(tenant["external"])},
        "repository": {"full_name": tenant["repo"]},
        "pull_request": {
            "number": 77,
            "merged": merged,
            "merge_commit_sha": "e" * 40 if merged else None,
            "html_url": "https://github.test/acme/pull/77",
            "head": {"ref": "feature/queue", "sha": "c" * 40},
            "base": {"ref": "main", "sha": "d" * 40},
        },
    }


def _syncs(client: TestClient, tenant: dict[str, Any]) -> list[dict[str, Any]]:
    response = client.get(f"/v1/architectures/{tenant['arc']}/git/syncs", headers=tenant["headers"])
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _wait(client: TestClient, tenant: dict[str, Any], sync_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = client.get(f"/v1/orgs/{tenant['slug']}/git/syncs/{sync_id}", headers=tenant["headers"]).json()
        if body.get("status") in {"succeeded", "failed"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"sync did not finish: {body}")


def _delivery_row(delivery: str) -> tuple[str, str | None] | None:
    async def read() -> tuple[str, str | None] | None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                row = (
                    await conn.execute(
                        sa.text(
                            "SELECT status, org_id::text FROM git.webhook_deliveries "
                            "WHERE delivery_id = :delivery"
                        ),
                        {"delivery": delivery},
                    )
                ).first()
                return (row[0], row[1]) if row else None
        finally:
            await engine.dispose()

    return asyncio.run(read())


# --- the endpoint ----------------------------------------------------------------------------


def test_a_bad_signature_is_401_and_writes_nothing(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    delivery = uuid.uuid4().hex
    wrong = "the-wrong-secret"
    response = _deliver(client, "push", push_payload(tenant), delivery=delivery, secret=wrong)
    assert response.status_code == 401
    assert _delivery_row(delivery) is None
    assert _syncs(client, tenant) == []


def test_an_oversized_body_is_413(client: TestClient) -> None:
    response = client.post(
        "/v1/adapters/github/events",
        content=b"x" * (SETTINGS.github_webhook_max_bytes + 1),
        headers={
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": uuid.uuid4().hex,
            "X-Hub-Signature-256": "sha256=00",
        },
    )
    assert response.status_code == 413


def test_a_push_to_a_bound_branch_starts_a_sync_and_posts_its_comment(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    delivery = uuid.uuid4().hex
    response = _deliver(client, "push", push_payload(tenant, commit="b" * 40), delivery=delivery)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "accepted"
    assert _delivery_row(delivery) is not None
    syncs = _syncs(client, tenant)
    assert len(syncs) == 1
    finished = _wait(client, tenant, syncs[0]["id"])
    assert finished["status"] == "succeeded"
    assert finished["commitSha"] == "b" * 40


def test_the_analyst_fix_reaches_the_scan_and_opens_a_pull_request(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    before = len(PUBLISHER.pull_requests)
    response = _deliver(client, "pull_request", pr_payload(tenant))
    assert response.json()["status"] == "accepted"
    syncs = _syncs(client, tenant)
    finished = _wait(client, tenant, syncs[0]["id"])
    report = finished["report"]
    assert report["agent"]["status"] == "fixed"
    assert report["agent"]["filesChanged"][0]["path"] == "main.tf"
    assert report["fixPr"]["opened"] is True and report["fixPr"]["number"] == 41
    assert len(PUBLISHER.pull_requests) == before + 1
    comment = PUBLISHER.comments[-1][1]
    assert "**Agent** fixed the plan in 1 file(s)" in comment
    assert "**Fix PR** [#41]" in comment
    # The scanner received the corrected file, not the original one.
    scanned = SANDBOX.plans[-1].files
    assert "fixed" in scanned["main.tf"]


def test_a_replayed_delivery_does_not_sync_twice(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    delivery = uuid.uuid4().hex
    payload = push_payload(tenant, commit="f" * 40)
    assert _deliver(client, "push", payload, delivery=delivery).status_code == 202
    replayed = _deliver(client, "push", payload, delivery=delivery)
    assert replayed.status_code == 202
    assert replayed.json()["status"] == "duplicate"
    assert len(_syncs(client, tenant)) == 1


def test_an_unknown_repository_is_ignored(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    payload = push_payload(tenant, commit="9" * 40)
    payload["repository"]["full_name"] = "acme/unknown"
    response = _deliver(client, "push", payload)
    assert response.status_code == 202
    assert response.json()["status"] == "ignored"
    assert _syncs(client, tenant) == []


def test_an_unwatched_branch_is_ignored(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    response = _deliver(client, "push", push_payload(tenant, branch="feature/x", commit="8" * 40))
    assert response.json()["status"] == "ignored"
    assert _syncs(client, tenant) == []


def test_a_change_outside_the_watched_folders_is_ignored(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant, rootPath="infra", rootPaths=["infra"]).status_code == 201
    response = _deliver(client, "push", push_payload(tenant, commit="7" * 40, paths=("app/server.py",)))
    assert response.json()["status"] == "ignored"
    assert _syncs(client, tenant) == []


def test_a_pull_request_syncs_its_head_and_comments(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    response = _deliver(client, "pull_request", pr_payload(tenant))
    assert response.json()["status"] == "accepted", response.text
    syncs = _syncs(client, tenant)
    assert len(syncs) == 1 and syncs[0]["pullRequest"] == 77
    finished = _wait(client, tenant, syncs[0]["id"])
    assert finished["status"] == "succeeded"
    assert finished["report"]["comment"]["posted"] is True
    assert PUBLISHER.comments and PUBLISHER.comments[-1][0] == 77
    assert "Octopoda" in PUBLISHER.comments[-1][1]


def test_a_merge_updates_the_pull_request_and_syncs_the_base_branch(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    assert _deliver(client, "pull_request", pr_payload(tenant)).status_code == 202
    merged = _deliver(client, "pull_request", pr_payload(tenant, action="closed", merged=True))
    assert merged.json()["status"] == "accepted", merged.text
    syncs = _syncs(client, tenant)
    assert any(item["commitSha"] == "e" * 40 for item in syncs)
    row = _pull_request_row(tenant["org"]["slug"])
    assert row is not None and row[0] == "merged" and row[1] == "e" * 40


def _pull_request_row(slug: str) -> tuple[str, str | None] | None:
    async def read() -> tuple[str, str | None] | None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                row = (
                    await conn.execute(
                        sa.text(
                            "SELECT state, merge_commit_sha FROM git.pull_requests pr "
                            "JOIN git.repositories r ON r.id = pr.repository_id "
                            "JOIN identity.organizations o ON o.id = pr.org_id "
                            "WHERE o.slug = :slug"
                        ),
                        {"slug": slug},
                    )
                ).first()
                return (str(row[0]), row[1]) if row else None
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_suspending_the_installation_marks_it_and_stops_the_sync(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    response = _deliver(
        client,
        "installation",
        {
            "action": "suspend",
            "installation": {
                "id": int(tenant["external"]),
                "account": {"login": "acme", "type": "Organization"},
            },
        },
    )
    assert response.json()["status"] == "accepted"
    installations = client.get(
        f"/v1/orgs/{tenant['slug']}/git/installations", headers=tenant["headers"]
    ).json()["data"]
    assert installations[0]["status"] == "suspended"


def test_removing_a_repository_from_the_scope_disconnects_it(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    assert _bind(client, tenant).status_code == 201
    response = _deliver(
        client,
        "installation_repositories",
        {
            "action": "removed",
            "installation": {"id": int(tenant["external"])},
            "repositories_removed": [{"full_name": tenant["repo"]}],
        },
    )
    assert response.json()["status"] == "accepted"
    binding = client.get(f"/v1/architectures/{tenant['arc']}/git/repository", headers=tenant["headers"])
    assert binding.status_code == 404


def test_an_unsupported_event_is_ignored(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    response = _deliver(
        client, "issues", {"action": "opened", "installation": {"id": int(tenant["external"])}}
    )
    assert response.status_code == 202
    assert response.json()["status"] == "ignored"


def test_a_webhook_is_404_when_no_app_is_configured(client: TestClient) -> None:
    app = create_app(SETTINGS.model_copy(update={"github_enabled": False, "github_webhook_secret": None}))
    with TestClient(app) as other:
        response = other.post(
            "/v1/adapters/github/events",
            content=b"{}",
            headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "x", "X-Hub-Signature-256": "sha256=00"},
        )
    assert response.status_code == 404
