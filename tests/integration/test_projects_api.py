"""Projects API against a real Postgres (skipped when the migrated DB is unavailable).

Covers the tenant gate on every route, slug uniqueness per scope, the role/scope matrix, archive
semantics and keyset pagination. Cross-tenant cases use a second *user* in a second org, so they go
through identity's membership check rather than a token shortcut.
"""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app
from app.modules.projects.application.services import ProjectsService
from app.modules.projects.infrastructure.repositories import (
    SqlArchitectureRepository,
    SqlProjectRepository,
)
from app.modules.projects.ports.inbound import ArchitectureScopeDTO


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM projects.projects LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="projects schema not available")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:  # runs lifespan → DB engine
        yield c


@pytest.fixture(scope="module", autouse=True)
def _purge_test_data() -> Iterator[None]:
    """Keep the dev database tidy: every org these tests create is slugged ``prj-…``."""
    yield

    async def purge() -> None:
        engine = create_async_engine(get_settings().database_url)
        test_orgs = "SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern"
        test_users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        statements: tuple[str, ...] = (
            f"DELETE FROM projects.architectures WHERE org_id IN ({test_orgs})",  # noqa: S608
            f"DELETE FROM projects.projects WHERE org_id IN ({test_orgs})",  # noqa: S608
            f"DELETE FROM audit.events WHERE org_id IN ({test_orgs})",  # noqa: S608
            f"DELETE FROM identity.api_tokens WHERE org_id IN ({test_orgs})",  # noqa: S608
            f"DELETE FROM identity.api_tokens WHERE created_by IN ({test_users})",  # noqa: S608
            f"DELETE FROM identity.memberships WHERE org_id IN ({test_orgs})",  # noqa: S608
            f"DELETE FROM identity.memberships WHERE user_id IN ({test_users})",  # noqa: S608
            "DELETE FROM identity.organizations WHERE slug LIKE :org_pattern",
            f"DELETE FROM identity.users WHERE id IN ({test_users})",  # noqa: S608
        )
        parameters = {"org_pattern": "prj-%", "user_pattern": "dev+%@octopoda.local"}
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


# --- helpers ---------------------------------------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _sign_in(client: TestClient) -> dict[str, Any]:
    email = f"dev+{uuid.uuid4().hex[:10]}@octopoda.local"
    res = client.post("/v1/auth/dev-token", json={"email": email})
    assert res.status_code == 200, res.text
    return res.json()


def _new_org(client: TestClient, token: str) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:10]
    res = client.post(
        "/v1/orgs",
        json={"name": f"Project tenant {suffix}", "slug": f"prj-{suffix}"},
        headers=_auth(token),
    )
    assert res.status_code == 201, res.text
    return res.json()["organization"]


def _new_project(client: TestClient, token: str, org: dict[str, Any], **payload: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"name": f"Orders {uuid.uuid4().hex[:6]}", **payload}
    res = client.post(f"/v1/orgs/{org['slug']}/projects", json=body, headers=_auth(token))
    assert res.status_code == 201, res.text
    return res.json()


def _new_architecture(client: TestClient, token: str, project_id: str, **payload: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"name": f"api {uuid.uuid4().hex[:6]}", **payload}
    res = client.post(f"/v1/projects/{project_id}/architectures", json=body, headers=_auth(token))
    assert res.status_code == 201, res.text
    return res.json()


def _add_membership(org_public_id: str, user_public_id: str, role: str) -> None:
    """Give an existing user a role in an org (member management itself is a later ticket)."""

    async def run() -> None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.text(
                        "INSERT INTO identity.memberships "
                        "(id, org_id, user_id, role, can_approve_proofs, created_at, updated_at) "
                        "VALUES (:id, :org_id, :user_id, :role, false, now(), now())"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "org_id": decode(org_public_id, IdPrefix.ORGANIZATION),
                        "user_id": decode(user_public_id, IdPrefix.USER),
                        "role": role,
                    },
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


def _token(client: TestClient, token: str, org_slug: str, **payload: Any) -> str:
    body: dict[str, Any] = {"name": f"tok {uuid.uuid4().hex[:6]}", "kind": "ci", **payload}
    res = client.post(f"/v1/orgs/{org_slug}/tokens", json=body, headers=_auth(token))
    assert res.status_code == 201, res.text
    secret: str = res.json()["secret"]
    return secret


# --- projects --------------------------------------------------------------------------------


def test_create_list_and_read_a_project(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])

    created = client.post(
        f"/v1/orgs/{org['slug']}/projects",
        json={"name": "Orders Platform", "description": "the ordering system"},
        headers=_auth(owner["accessToken"]),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["id"].startswith("prj_")
    assert body["orgId"] == org["id"]
    assert body["slug"] == "orders-platform"
    assert body["description"] == "the ordering system"
    assert body["archivedAt"] is None
    assert body["createdAt"] and body["updatedAt"]

    for org_ref in (org["slug"], org["id"]):
        listing = client.get(f"/v1/orgs/{org_ref}/projects", headers=_auth(owner["accessToken"]))
        assert listing.status_code == 200
        page = listing.json()
        assert [item["id"] for item in page["data"]] == [body["id"]]
        assert page["nextCursor"] is None

    single = client.get(f"/v1/projects/{body['id']}", headers=_auth(owner["accessToken"]))
    assert single.status_code == 200
    assert single.json()["name"] == "Orders Platform"


def test_explicit_slug_is_kept_and_must_be_lowercase(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])

    created = _new_project(client, owner["accessToken"], org, slug="orders-platform")
    assert created["slug"] == "orders-platform"

    rejected = client.post(
        f"/v1/orgs/{org['slug']}/projects",
        json={"name": "Orders", "slug": "Orders-Platform"},
        headers=_auth(owner["accessToken"]),
    )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "OCTO_VALIDATION_FAILED"


def test_duplicate_slug_is_per_org(client: TestClient) -> None:
    owner = _sign_in(client)
    first = _new_org(client, owner["accessToken"])
    second = _new_org(client, owner["accessToken"])

    _new_project(client, owner["accessToken"], first, slug="orders-platform")

    duplicate = client.post(
        f"/v1/orgs/{first['slug']}/projects",
        json={"name": "Orders again", "slug": "orders-platform"},
        headers=_auth(owner["accessToken"]),
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "OCTO_PRJ_409_SLUG_TAKEN"

    elsewhere = _new_project(client, owner["accessToken"], second, slug="orders-platform")
    assert elsewhere["orgId"] == second["id"]


# --- roles and scopes ------------------------------------------------------------------------


def test_viewer_can_read_but_not_create(client: TestClient) -> None:
    owner = _sign_in(client)
    viewer = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    _add_membership(org["id"], viewer["actor"]["id"], "viewer")
    _new_project(client, owner["accessToken"], org)

    listing = client.get(f"/v1/orgs/{org['slug']}/projects", headers=_auth(viewer["accessToken"]))
    assert listing.status_code == 200
    assert len(listing.json()["data"]) == 1

    denied = client.post(
        f"/v1/orgs/{org['slug']}/projects",
        json={"name": "Nope"},
        headers=_auth(viewer["accessToken"]),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "OCTO_ID_403_ROLE_REQUIRED"


def test_engineer_renames_but_only_admin_archives(client: TestClient) -> None:
    owner = _sign_in(client)
    engineer = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    _add_membership(org["id"], engineer["actor"]["id"], "engineer")
    project = _new_project(client, owner["accessToken"], org)

    renamed = client.patch(
        f"/v1/projects/{project['id']}",
        json={"name": "Orders v2"},
        headers=_auth(engineer["accessToken"]),
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Orders v2"

    denied = client.patch(
        f"/v1/projects/{project['id']}",
        json={"archived": True},
        headers=_auth(engineer["accessToken"]),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "OCTO_ID_403_ROLE_REQUIRED"

    archived = client.patch(
        f"/v1/projects/{project['id']}",
        json={"archived": True},
        headers=_auth(owner["accessToken"]),
    )
    assert archived.status_code == 200
    assert archived.json()["archivedAt"] is not None


def test_token_scopes_gate_writes(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    read_only = _token(client, owner["accessToken"], org["slug"], scopes=["arch:read"])

    denied = client.post(f"/v1/orgs/{org['slug']}/projects", json={"name": "Nope"}, headers=_auth(read_only))
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "OCTO_PRJ_403_SCOPE_REQUIRED"

    listing = client.get(f"/v1/orgs/{org['slug']}/projects", headers=_auth(read_only))
    assert listing.status_code == 200


def test_token_pinned_to_a_project_sees_only_that_project(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    visible = _new_project(client, owner["accessToken"], org)
    hidden = _new_project(client, owner["accessToken"], org)
    pinned = _token(
        client, owner["accessToken"], org["slug"], scopes=["arch:read"], projectIds=[visible["id"]]
    )

    listing = client.get(f"/v1/orgs/{org['slug']}/projects", headers=_auth(pinned))
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()["data"]] == [visible["id"]]

    assert client.get(f"/v1/projects/{visible['id']}", headers=_auth(pinned)).status_code == 200
    denied = client.get(f"/v1/projects/{hidden['id']}", headers=_auth(pinned))
    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "OCTO_PRJ_404_NOT_FOUND"


# --- tenancy ---------------------------------------------------------------------------------


def test_another_tenant_gets_404_on_every_route(client: TestClient) -> None:
    owner = _sign_in(client)
    outsider = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)
    architecture = _new_architecture(client, owner["accessToken"], project["id"])

    project_read = client.get(f"/v1/projects/{project['id']}", headers=_auth(outsider["accessToken"]))
    assert project_read.status_code == 404
    assert project_read.json()["error"]["code"] == "OCTO_PRJ_404_NOT_FOUND"

    nested = client.get(f"/v1/projects/{project['id']}/architectures", headers=_auth(outsider["accessToken"]))
    assert nested.status_code == 404

    architecture_read = client.get(
        f"/v1/architectures/{architecture['id']}", headers=_auth(outsider["accessToken"])
    )
    assert architecture_read.status_code == 404
    assert architecture_read.json()["error"]["code"] == "OCTO_PRJ_404_ARCH_NOT_FOUND"

    patched = client.patch(
        f"/v1/projects/{project['id']}",
        json={"archived": True},
        headers=_auth(outsider["accessToken"]),
    )
    assert patched.status_code == 404


def test_malformed_public_ids_are_404_not_422(client: TestClient) -> None:
    owner = _sign_in(client)

    for path in ("/v1/projects/prj_not-a-real-id", "/v1/architectures/arc_nope"):
        res = client.get(path, headers=_auth(owner["accessToken"]))
        assert res.status_code == 404, path
        assert res.json()["error"]["code"].startswith("OCTO_PRJ_404")


# --- architectures ---------------------------------------------------------------------------


def test_architecture_defaults_and_explicit_values(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)

    defaulted = _new_architecture(client, owner["accessToken"], project["id"], name="orders-api")
    assert defaulted["projectId"] == project["id"]
    assert defaulted["slug"] == "orders-api"
    assert (defaulted["provider"], defaulted["region"], defaulted["environment"]) == (
        "aws",
        "me-central-1",
        "prod",
    )

    explicit = _new_architecture(
        client,
        owner["accessToken"],
        project["id"],
        name="orders-batch",
        region="eu-west-1",
        environment="staging",
    )
    assert (explicit["region"], explicit["environment"]) == ("eu-west-1", "staging")

    listed = client.get(f"/v1/projects/{project['id']}/architectures", headers=_auth(owner["accessToken"]))
    assert listed.status_code == 200
    assert {item["id"] for item in listed.json()["data"]} == {defaulted["id"], explicit["id"]}


def test_architecture_slug_is_unique_per_project(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    first = _new_project(client, owner["accessToken"], org)
    second = _new_project(client, owner["accessToken"], org)
    _new_architecture(client, owner["accessToken"], first["id"], name="orders-api")

    duplicate = client.post(
        f"/v1/projects/{first['id']}/architectures",
        json={"name": "orders-api"},
        headers=_auth(owner["accessToken"]),
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "OCTO_PRJ_409_SLUG_TAKEN"

    sibling = _new_architecture(client, owner["accessToken"], second["id"], name="orders-api")
    assert sibling["projectId"] == second["id"]


def test_unsupported_provider_is_rejected(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)

    res = client.post(
        f"/v1/projects/{project['id']}/architectures",
        json={"name": "orders-api", "provider": "gcp"},
        headers=_auth(owner["accessToken"]),
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "OCTO_VALIDATION_FAILED"


def test_architecture_patch_rejects_provider_and_mixed_actions(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)
    architecture = _new_architecture(client, owner["accessToken"], project["id"])

    for payload in (
        {"provider": "gcp"},
        {},
        {"name": "renamed", "archived": True},
    ):
        res = client.patch(
            f"/v1/architectures/{architecture['id']}",
            json=payload,
            headers=_auth(owner["accessToken"]),
        )
        assert res.status_code == 422, payload
        assert res.json()["error"]["code"] == "OCTO_VALIDATION_FAILED"

    relabelled = client.patch(
        f"/v1/architectures/{architecture['id']}",
        json={"environment": "staging"},
        headers=_auth(owner["accessToken"]),
    )
    assert relabelled.status_code == 200
    assert relabelled.json()["environment"] == "staging"


# --- archive semantics -----------------------------------------------------------------------


def test_archived_project_is_hidden_but_readable_and_restorable(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)
    architecture = _new_architecture(client, owner["accessToken"], project["id"])

    archived = client.patch(
        f"/v1/projects/{project['id']}",
        json={"archived": True},
        headers=_auth(owner["accessToken"]),
    )
    assert archived.status_code == 200

    hidden = client.get(f"/v1/orgs/{org['slug']}/projects", headers=_auth(owner["accessToken"]))
    assert hidden.json()["data"] == []

    shown = client.get(
        f"/v1/orgs/{org['slug']}/projects?includeArchived=true",
        headers=_auth(owner["accessToken"]),
    )
    assert [item["id"] for item in shown.json()["data"]] == [project["id"]]

    readable = client.get(f"/v1/projects/{project['id']}", headers=_auth(owner["accessToken"]))
    assert readable.status_code == 200
    assert readable.json()["archivedAt"] is not None

    rename = client.patch(
        f"/v1/projects/{project['id']}",
        json={"name": "Renamed"},
        headers=_auth(owner["accessToken"]),
    )
    assert rename.status_code == 409
    assert rename.json()["error"]["code"] == "OCTO_PRJ_409_ARCHIVED"

    blocked = client.post(
        f"/v1/projects/{project['id']}/architectures",
        json={"name": "new-one"},
        headers=_auth(owner["accessToken"]),
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "OCTO_PRJ_409_ARCHIVED"

    extended = client.patch(
        f"/v1/architectures/{architecture['id']}",
        json={"name": "renamed"},
        headers=_auth(owner["accessToken"]),
    )
    assert extended.status_code == 409

    restored = client.patch(
        f"/v1/projects/{project['id']}",
        json={"archived": False},
        headers=_auth(owner["accessToken"]),
    )
    assert restored.status_code == 200
    assert restored.json()["archivedAt"] is None


def test_archived_architecture_is_hidden_but_readable(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)
    architecture = _new_architecture(client, owner["accessToken"], project["id"])

    archived = client.patch(
        f"/v1/architectures/{architecture['id']}",
        json={"archived": True},
        headers=_auth(owner["accessToken"]),
    )
    assert archived.status_code == 200
    assert archived.json()["archivedAt"] is not None

    hidden = client.get(f"/v1/projects/{project['id']}/architectures", headers=_auth(owner["accessToken"]))
    assert hidden.json()["data"] == []

    shown = client.get(
        f"/v1/projects/{project['id']}/architectures?includeArchived=true",
        headers=_auth(owner["accessToken"]),
    )
    assert [item["id"] for item in shown.json()["data"]] == [architecture["id"]]

    readable = client.get(f"/v1/architectures/{architecture['id']}", headers=_auth(owner["accessToken"]))
    assert readable.status_code == 200


# --- pagination ------------------------------------------------------------------------------


def test_pagination_continues_without_overlap(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    created = [_new_project(client, owner["accessToken"], org, name=f"Orders {index}") for index in range(3)]

    first = client.get(f"/v1/orgs/{org['slug']}/projects?limit=2", headers=_auth(owner["accessToken"])).json()
    assert len(first["data"]) == 2
    assert first["nextCursor"]

    second = client.get(
        f"/v1/orgs/{org['slug']}/projects?limit=2&cursor={first['nextCursor']}",
        headers=_auth(owner["accessToken"]),
    ).json()
    assert len(second["data"]) == 1

    seen = [item["id"] for item in first["data"] + second["data"]]
    assert sorted(seen) == sorted(item["id"] for item in created)
    assert second["nextCursor"] is None


def test_malformed_cursor_is_422(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])

    res = client.get(
        f"/v1/orgs/{org['slug']}/projects?cursor=not-a-cursor", headers=_auth(owner["accessToken"])
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "OCTO_VALIDATION_FAILED"


# --- cross-module facade ---------------------------------------------------------------------


def _scope(org_id: str, architecture_id: str) -> ArchitectureScopeDTO | None:
    """Call the facade the way warehouse will: its own engine, no HTTP, no request context."""

    async def run() -> ArchitectureScopeDTO | None:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with AsyncSession(engine) as session:
                service = ProjectsService(
                    session,
                    projects=SqlProjectRepository(session),
                    architectures=SqlArchitectureRepository(session),
                )
                return await service.get_architecture_scope(
                    decode(org_id, IdPrefix.ORGANIZATION),
                    decode(architecture_id, IdPrefix.ARCHITECTURE),
                )
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_architecture_scope_is_the_single_tenant_gate(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)
    architecture = _new_architecture(client, owner["accessToken"], project["id"])

    scope = _scope(org["id"], architecture["id"])
    assert scope is not None
    assert (scope.org_id, scope.project_id, scope.architecture_id) == (
        decode(org["id"], IdPrefix.ORGANIZATION),
        decode(project["id"], IdPrefix.PROJECT),
        decode(architecture["id"], IdPrefix.ARCHITECTURE),
    )
    assert scope.provider.value == "aws"
    assert scope.archived is False

    other_org = _new_org(client, owner["accessToken"])
    assert _scope(other_org["id"], architecture["id"]) is None
    assert _scope(org["id"], f"{IdPrefix.ARCHITECTURE}_{'0' * 26}") is None


def test_updated_at_moves_forward(client: TestClient) -> None:
    owner = _sign_in(client)
    org = _new_org(client, owner["accessToken"])
    project = _new_project(client, owner["accessToken"], org)

    renamed = client.patch(
        f"/v1/projects/{project['id']}",
        json={"name": "Orders later"},
        headers=_auth(owner["accessToken"]),
    ).json()

    before = datetime.fromisoformat(project["updatedAt"])
    after = datetime.fromisoformat(renamed["updatedAt"])
    assert after > before
    assert after.tzinfo is not None
    assert datetime.now(UTC) >= after
