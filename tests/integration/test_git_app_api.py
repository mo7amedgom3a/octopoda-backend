"""The GitHub App connection flow against a real Postgres, with the App API faked.

Covers the signed install round trip, the repository picker, binding rules (installation scope,
conflicts, cross-tenant 404) and that nothing needs a live GitHub App to be exercised.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.deps import get_github_client, get_repo_sources
from app.core.config import get_settings
from app.main import create_app
from app.modules.git_integration.infrastructure.mock_source import MockRepoSource
from app.modules.git_integration.ports.outbound import GitHubAccount, GitHubRepository, RepoSnapshot

PREFIX = "gapp-"
EMAIL = "dev+gapp"


class FakeGitHub:
    """The ``GitHubApp`` port: one installation per test tenant, no network."""

    def __init__(self) -> None:
        self.accounts: list[GitHubAccount] = []
        self.repositories_by_installation: dict[str, list[GitHubRepository]] = {
            "1002": [
                GitHubRepository(full_name="octocat/infra", private=False, default_branch="main"),
            ]
        }
        self.calls: list[str] = []
        self._next = 2000
        self.accounts.append(
            GitHubAccount(external_id="1002", account_login="octocat", account_type="User", suspended=True)
        )

    def add_installation(self, account: str = "acme", *, suspended: bool = False) -> str:
        self._next += 1
        external_id = str(self._next)
        self.accounts.append(
            GitHubAccount(
                external_id=external_id,
                account_login=f"{account}{external_id}",
                account_type="Organization",
                suspended=suspended,
            )
        )
        self.repositories_by_installation[external_id] = [
            GitHubRepository(full_name="acme/orders-infra", private=True, default_branch="main"),
            GitHubRepository(full_name="acme/payments-infra", private=False, default_branch="dev"),
        ]
        return external_id

    async def installations(self) -> list[GitHubAccount]:
        self.calls.append("installations")
        return list(self.accounts)

    async def repositories(self, external_id: str) -> list[GitHubRepository]:
        self.calls.append(f"repositories:{external_id}")
        return list(self.repositories_by_installation.get(external_id, []))

    async def default_branch(self, external_id: str, full_name: str) -> str | None:
        self.calls.append(f"default_branch:{external_id}:{full_name}")
        for item in self.repositories_by_installation.get(external_id, []):
            if item.full_name == full_name:
                return item.default_branch
        return None


class FakeRepoSource:
    provider = "github"

    async def repositories(self) -> list[str]:
        return []

    async def exists(self, full_name: str) -> bool:
        return full_name.startswith("acme/")

    async def fetch(
        self,
        full_name: str,
        *,
        ref: str,
        branch: str,
        root_path: str,
        installation: str | None = None,
    ) -> RepoSnapshot:
        raise NotImplementedError("the sync is covered by test_git_sync_api")


SETTINGS = get_settings().model_copy(
    update={
        "realtime_enabled": False,
        "github_enabled": True,
        "github_app_id": 1234,
        "github_app_private_key": SecretStr("-----BEGIN PRIVATE KEY-----\nnot-used\n"),
        "github_webhook_secret": SecretStr("test-webhook-secret"),
        "github_app_slug": "octopoda-test",
        "github_setup_redirect_url": "http://ui.test/orgs/acme/settings",
    }
)
GITHUB = FakeGitHub()


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT account_login FROM git.installations LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="git schema (migration 0015) not available")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    app = create_app(SETTINGS)
    app.dependency_overrides[get_github_client] = lambda: GITHUB
    app.dependency_overrides[get_repo_sources] = lambda: {
        "mock": MockRepoSource(),
        "github": FakeRepoSource(),
    }
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    yield

    async def purge() -> None:
        orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        tables = (
            "git.installations",
            "git.webhook_deliveries",
            "git.ci_syncs",
            "git.repositories",
            "core.idempotency_keys",
            "audit.events",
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
        parameters = {"org_pattern": f"{PREFIX}%", "user_pattern": f"{EMAIL}%@octopoda.local"}
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


def _tenant(client: TestClient) -> dict[str, Any]:
    email = f"{EMAIL}{uuid.uuid4().hex[:8]}@octopoda.local"
    auth = client.post("/v1/auth/dev-token", json={"email": email}).json()
    headers = {"Authorization": f"Bearer {auth['accessToken']}"}
    slug = f"{PREFIX}{uuid.uuid4().hex[:8]}"
    org = client.post("/v1/orgs", headers=headers, json={"name": "Git App tenant", "slug": slug}).json()[
        "organization"
    ]
    project = client.post(f"/v1/orgs/{slug}/projects", headers=headers, json={"name": "Orders"}).json()
    arc = client.post(
        f"/v1/projects/{project['id']}/architectures",
        headers=headers,
        json={"name": "orders-infra", "region": "us-east-1"},
    ).json()
    return {"headers": headers, "org": org, "project": project, "arc": arc["id"], "slug": slug}


def _install(
    client: TestClient,
    tenant: dict[str, Any],
    external_id: str | None = None,
    *,
    account: str = "acme",
    suspended: bool = False,
) -> Any:
    installation = external_id or GITHUB.add_installation(account, suspended=suspended)
    started = client.post(f"/v1/architectures/{tenant['arc']}/git/connect-url", headers=tenant["headers"])
    assert started.status_code == 200, started.text
    state = started.json()["url"].split("state=", 1)[1]
    return client.get(
        "/v1/git/setup",
        params={"installation_id": installation, "setup_action": "install", "state": state},
        follow_redirects=False,
    )


def _installation_id(client: TestClient, tenant: dict[str, Any]) -> str:
    return str(_installations(client, tenant)[0]["id"])


def _installations(client: TestClient, tenant: dict[str, Any]) -> list[dict[str, Any]]:
    response = client.get(f"/v1/orgs/{tenant['slug']}/git/installations", headers=tenant["headers"])
    assert response.status_code == 200, response.text
    return response.json()["data"]


# --- the install round trip ---------------------------------------------------------------------


def test_connect_url_points_at_the_app_with_a_signed_state(client: TestClient) -> None:
    tenant = _tenant(client)
    response = client.post(f"/v1/architectures/{tenant['arc']}/git/connect-url", headers=tenant["headers"])
    assert response.status_code == 200
    body = response.json()
    assert body["url"].startswith("https://github.com/apps/octopoda-test/installations/new?state=")
    assert body["expiresAt"]


def test_setup_records_the_installation_and_redirects_to_the_studio(client: TestClient) -> None:
    tenant = _tenant(client)
    response = _install(client, tenant)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("http://ui.test/orgs/acme/settings?installation=")
    installations = _installations(client, tenant)
    assert len(installations) == 1
    assert installations[0]["account"].startswith("acme")
    assert installations[0]["status"] == "active"
    assert installations[0]["boundRepositories"] == 0


def test_the_install_state_is_single_use(client: TestClient) -> None:
    tenant = _tenant(client)
    installation = GITHUB.add_installation()
    started = client.post(f"/v1/architectures/{tenant['arc']}/git/connect-url", headers=tenant["headers"])
    state = started.json()["url"].split("state=", 1)[1]
    params = {"installation_id": installation, "setup_action": "install", "state": state}
    assert client.get("/v1/git/setup", params=params, follow_redirects=False).status_code == 302
    replayed = client.get("/v1/git/setup", params=params, follow_redirects=False)
    assert replayed.status_code == 302
    assert "status=error" in replayed.headers["location"]


def test_a_suspended_installation_is_recorded_but_cannot_bind(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant, account="octocat", suspended=True)
    installations = _installations(client, tenant)
    assert installations[0]["status"] == "suspended"
    binding = client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository",
        headers=tenant["headers"],
        json={
            "provider": "github",
            "installation": installations[0]["id"],
            "fullName": "acme/orders-infra",
        },
    )
    assert binding.status_code == 422
    assert "suspended" in binding.text


def test_setup_without_a_state_is_refused(client: TestClient) -> None:
    response = client.get("/v1/git/setup", params={"installation_id": "1001"}, follow_redirects=False)
    assert response.status_code == 302
    assert "status=error" in response.headers["location"]


# --- the picker and the binding -----------------------------------------------------------------


def test_the_picker_lists_only_that_installations_repositories(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    installation = _installations(client, tenant)[0]
    response = client.get(
        f"/v1/orgs/{tenant['slug']}/git/installations/{installation['id']}/repositories",
        headers=tenant["headers"],
    )
    assert response.status_code == 200, response.text
    names = [item["fullName"] for item in response.json()["data"]]
    assert names == ["acme/orders-infra", "acme/payments-infra"]


def test_binding_uses_the_installation_default_branch_and_scope(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    installation = _installations(client, tenant)[0]
    created = client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository",
        headers=tenant["headers"],
        json={
            "provider": "github",
            "installation": installation["id"],
            "fullName": "acme/payments-infra",
            "rootPath": "infra/prod",
            "rootPaths": ["infra/prod", "modules"],
            "branches": ["dev", "release/*"],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["branch"] == "dev"  # GitHub's default branch, not the request's default
    assert body["rootPaths"] == ["infra/prod", "modules"]
    assert body["branches"] == ["dev", "release/*"]
    assert body["installation"] == installation["id"]

    fetched = client.get(f"/v1/architectures/{tenant['arc']}/git/repository", headers=tenant["headers"])
    assert fetched.json()["rootPaths"] == ["infra/prod", "modules"]
    assert _installations(client, tenant)[0]["boundRepositories"] == 1


def test_a_repository_outside_the_installation_scope_is_refused(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    installation = _installations(client, tenant)[0]
    refused = client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository",
        headers=tenant["headers"],
        json={
            "provider": "github",
            "installation": installation["id"],
            "fullName": "someone/else",
        },
    )
    assert refused.status_code == 422
    assert "scope of this installation" in refused.text


def test_the_same_installation_cannot_be_claimed_by_two_orgs(client: TestClient) -> None:
    first = _tenant(client)
    installation = GITHUB.add_installation()
    assert _install(client, first, external_id=installation).status_code == 302
    second = _tenant(client)
    response = _install(client, second, external_id=installation)
    assert response.status_code == 302
    assert "reason=OCTO_GIT_409_INSTALLATION_CLAIMED" in response.headers["location"]


def test_an_installation_from_another_org_is_a_404(client: TestClient) -> None:
    owner = _tenant(client)
    _install(client, owner)
    installation = _installations(client, owner)[0]
    stranger = _tenant(client)
    response = client.post(
        f"/v1/architectures/{stranger['arc']}/git/repository",
        headers=stranger["headers"],
        json={
            "provider": "github",
            "installation": installation["id"],
            "fullName": "acme/orders-infra",
        },
    )
    assert response.status_code == 404


def test_a_second_binding_of_the_same_root_conflicts(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    installation = _installations(client, tenant)[0]
    payload = {
        "provider": "github",
        "installation": installation["id"],
        "fullName": "acme/orders-infra",
    }
    first = client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository", headers=tenant["headers"], json=payload
    )
    assert first.status_code == 201, first.text
    second_arc = client.post(
        f"/v1/projects/{tenant['project']['id']}/architectures",
        headers=tenant["headers"],
        json={"name": "other", "region": "us-east-1"},
    ).json()
    again = client.post(
        f"/v1/architectures/{second_arc['id']}/git/repository", headers=tenant["headers"], json=payload
    )
    assert again.status_code == 409


def test_a_token_without_admin_scope_cannot_bind(client: TestClient) -> None:
    tenant = _tenant(client)
    _install(client, tenant)
    installation = _installation_id(client, tenant)
    issued = client.post(
        f"/v1/orgs/{tenant['slug']}/tokens",
        headers=tenant["headers"],
        json={"name": "read only", "kind": "personal", "scopes": ["arch:read"]},
    )
    assert issued.status_code == 201, issued.text
    headers = {"Authorization": f"Bearer {issued.json()['secret']}"}
    response = client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository",
        headers=headers,
        json={"provider": "github", "installation": installation, "fullName": "acme/orders-infra"},
    )
    assert response.status_code == 403
    # The same token may read the binding it cannot change.
    assert client.get(f"/v1/orgs/{tenant['slug']}/git/installations", headers=headers).status_code == 403


def test_mock_bindings_keep_working_alongside_github(client: TestClient) -> None:
    tenant = _tenant(client)
    created = client.post(
        f"/v1/architectures/{tenant['arc']}/git/repository",
        headers=tenant["headers"],
        json={"provider": "mock", "fullName": "octopoda-examples/orders-infra", "branch": "main"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["installation"] is None
    assert body["rootPaths"] == ["."]
    assert body["branches"] == ["main"]
