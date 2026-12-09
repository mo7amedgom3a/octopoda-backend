"""Identity API against a real Postgres (skipped when the migrated DB is unavailable).

Covers the four failure modes that matter: no credential (401), wrong tenant (404), insufficient
role or scope (403), and revoked/expired credentials (401). Also checks that secrets never appear
in a response after creation and that the one-time secret actually works.
"""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings, get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM identity.memberships LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="identity schema not available")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:  # runs lifespan → DB engine
        yield c


@pytest.fixture(scope="module", autouse=True)
def _purge_test_orgs() -> Iterator[None]:
    """Keep the dev database tidy: every org these tests create is slugged ``tenant-…``."""
    yield

    async def purge() -> None:
        engine = create_async_engine(get_settings().database_url)
        test_users = "SELECT id FROM identity.users WHERE email LIKE :user_pattern"
        statements: tuple[str, ...] = (
            "DELETE FROM audit.events WHERE org_id IN "
            "(SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern)",
            "DELETE FROM identity.api_tokens WHERE org_id IN "
            "(SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern)",
            f"DELETE FROM identity.api_tokens WHERE created_by IN ({test_users})",  # noqa: S608
            "DELETE FROM identity.memberships WHERE org_id IN "
            "(SELECT id FROM identity.organizations WHERE slug LIKE :org_pattern)",
            f"DELETE FROM identity.memberships WHERE user_id IN ({test_users})",  # noqa: S608
            "DELETE FROM identity.organizations WHERE slug LIKE :org_pattern",
            f"DELETE FROM identity.users WHERE id IN ({test_users})",  # noqa: S608
        )
        parameters = {"org_pattern": "tenant-%", "user_pattern": "dev+%@octopoda.local"}
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(sa.text(statement), parameters)
        finally:
            await engine.dispose()

    asyncio.run(purge())


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _dev_sign_in(client: TestClient, email: str | None = None) -> dict[str, Any]:
    payload: dict[str, str] = {}
    if email:
        payload["email"] = email
    else:
        payload["email"] = f"dev+{uuid.uuid4().hex[:10]}@octopoda.local"
    res = client.post("/v1/auth/dev-token", json=payload)
    assert res.status_code == 200, res.text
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


def _new_org(client: TestClient, token: str) -> dict[str, Any]:
    res = client.post("/v1/orgs", json={"name": f"Tenant {uuid.uuid4().hex[:8]}"}, headers=_auth(token))
    assert res.status_code == 201, res.text
    return res.json()["organization"]


# --- sign-in and /me -------------------------------------------------------------------------


def test_dev_token_bootstraps_and_me_lists_the_org(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    assert dev["tokenType"] == "Bearer"
    assert dev["role"] == "owner"
    assert dev["organization"]["slug"] == "acme"
    assert "admin" in dev["scopes"]

    me = client.get("/v1/me", headers=_auth(dev["accessToken"]))
    assert me.status_code == 200
    body = me.json()
    assert body["actor"]["type"] == "user"
    assert any(m["organization"]["slug"] == "acme" for m in body["memberships"])


def test_dev_token_is_idempotent(client: TestClient) -> None:
    email = f"dev+{uuid.uuid4().hex[:10]}@octopoda.local"
    first = _dev_sign_in(client, email)
    second = _dev_sign_in(client, email)
    assert first["actor"]["id"] == second["actor"]["id"]
    assert first["organization"]["id"] == second["organization"]["id"]


def test_dev_token_is_disabled_outside_local() -> None:
    # No dotenv: the local sandbox/gateway settings must not decide whether a production app boots.
    settings = Settings(environment="production", auth_jwt_secret=SecretStr("x" * 40), _env_file=None)
    with TestClient(create_app(settings)) as production:
        res = production.post("/v1/auth/dev-token", json={})
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "OCTO_ID_404_DEV_AUTH_DISABLED"


# --- authentication failures -----------------------------------------------------------------


def test_missing_or_invalid_credentials_are_401(client: TestClient) -> None:
    missing = client.get("/v1/me")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"].startswith("Bearer")
    assert missing.json()["error"]["requestId"]

    garbage = client.get("/v1/me", headers=_auth("not-a-real-credential"))
    assert garbage.status_code == 401
    assert garbage.json()["error"]["code"] == "OCTO_ID_401_UNAUTHENTICATED"

    wrong_prefix = client.get("/v1/me", headers=_auth("oct_AAAAAAAA_" + "0" * 64))
    assert wrong_prefix.status_code == 401


# --- tenants ---------------------------------------------------------------------------------


def test_org_resolves_by_slug_and_by_id(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    by_slug = client.get("/v1/orgs/acme", headers=_auth(dev["accessToken"]))
    by_id = client.get(f"/v1/orgs/{dev['organization']['id']}", headers=_auth(dev["accessToken"]))
    assert by_slug.status_code == 200
    assert by_id.status_code == 200
    assert by_slug.json()["organization"]["id"] == by_id.json()["organization"]["id"]


def test_unknown_org_is_404(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    res = client.get("/v1/orgs/org_" + "0" * 26, headers=_auth(dev["accessToken"]))
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "OCTO_ID_404_ORG_NOT_FOUND"


def test_create_org_and_duplicate_slug(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    suffix = uuid.uuid4().hex[:10]
    name = f"Tenant {suffix}"
    created = client.post(
        "/v1/orgs",
        json={"name": name, "slug": f"tenant-{suffix}"},
        headers=_auth(dev["accessToken"]),
    )
    assert created.status_code == 201
    org = created.json()
    assert org["role"] == "owner"

    duplicate = client.post("/v1/orgs", json={"name": name}, headers=_auth(dev["accessToken"]))
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "OCTO_ID_409_SLUG_TAKEN"


def test_cross_tenant_is_404_not_403(client: TestClient) -> None:
    owner = _dev_sign_in(client)
    outsider = _dev_sign_in(client)
    org = _new_org(client, owner["accessToken"])
    res = client.get(f"/v1/orgs/{org['slug']}", headers=_auth(outsider["accessToken"]))
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "OCTO_ID_404_ORG_NOT_FOUND"


def test_token_of_another_tenant_is_404(client: TestClient) -> None:
    owner = _dev_sign_in(client)
    org = _new_org(client, owner["accessToken"])
    token = client.post(
        "/v1/orgs/acme/tokens",
        json={"name": "ci", "kind": "ci"},
        headers=_auth(owner["accessToken"]),
    ).json()
    res = client.get(f"/v1/orgs/{org['slug']}", headers=_auth(token["secret"]))
    assert res.status_code == 404


# --- authorization matrix --------------------------------------------------------------------


def test_viewer_cannot_create_tokens(client: TestClient) -> None:
    owner = _dev_sign_in(client)
    viewer = _dev_sign_in(client)
    org = _new_org(client, owner["accessToken"])
    _add_membership(org["id"], viewer["actor"]["id"], "viewer")

    res = client.post(
        f"/v1/orgs/{org['slug']}/tokens",
        json={"name": "nope", "kind": "ci"},
        headers=_auth(viewer["accessToken"]),
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "OCTO_ID_403_ROLE_REQUIRED"


def test_token_scopes_can_be_narrowed(client: TestClient) -> None:
    """Only admins/owners may mint tokens (matrix), and they may narrow the scopes.

    Escalation (asking for a scope above the caller's role) is unreachable through the API while
    only admins/owners can create tokens, so it is covered directly in the policy unit test.
    """
    owner = _dev_sign_in(client)
    created = client.post(
        "/v1/orgs/acme/tokens",
        json={"name": "readonly", "kind": "ci", "scopes": ["arch:read"]},
        headers=_auth(owner["accessToken"]),
    )
    assert created.status_code == 201
    body = created.json()
    assert body["scopes"] == ["arch:read"]
    me = client.get("/v1/me", headers=_auth(body["secret"]))
    assert me.json()["scopes"] == ["arch:read"]


# --- API tokens ------------------------------------------------------------------------------


def test_token_lifecycle(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    token = _auth(dev["accessToken"])
    org = dev["organization"]["slug"]

    created = client.post(
        f"/v1/orgs/{org}/tokens", json={"name": "github-actions", "kind": "ci"}, headers=token
    )
    assert created.status_code == 201
    body = created.json()
    assert body["secret"].startswith(body["tokenPrefix"])
    assert body["scopes"] == ["arch:read", "arch:write", "runs:write"]
    assert "secretHash" not in body and "secret_hash" not in body

    # the secret authenticates as a CI actor
    me = client.get("/v1/me", headers=_auth(body["secret"]))
    assert me.status_code == 200
    assert me.json()["actor"]["type"] == "ci"

    # listing never leaks the secret or a hash
    listing = client.get(f"/v1/orgs/{org}/tokens", headers=token)
    assert listing.status_code == 200
    for item in listing.json()["data"]:
        assert "secret" not in item
        assert not any("hash" in key.lower() for key in item)

    # revoke is immediate and idempotent
    revoked = client.delete(f"/v1/orgs/{org}/tokens/{body['id']}", headers=token)
    assert revoked.status_code == 204
    assert client.get("/v1/me", headers=_auth(body["secret"])).status_code == 401
    assert client.delete(f"/v1/orgs/{org}/tokens/{body['id']}", headers=token).status_code == 204


def test_last_used_is_throttled(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    token = _auth(dev["accessToken"])
    org = dev["organization"]["slug"]
    secret = client.post(
        f"/v1/orgs/{org}/tokens", json={"name": "throttle", "kind": "ci"}, headers=token
    ).json()["secret"]

    client.get("/v1/me", headers=_auth(secret))
    first = _last_used(client, token, org, "throttle")
    assert first is not None

    client.get("/v1/me", headers=_auth(secret))
    second = _last_used(client, token, org, "throttle")
    assert second == first  # within the 60 s window


def _last_used(client: TestClient, token: dict[str, str], org: str, name: str) -> str | None:
    items = client.get(f"/v1/orgs/{org}/tokens", headers=token).json()["data"]
    match = next(item for item in items if item["name"] == name)
    value: str | None = match["lastUsedAt"]
    return value


def test_expired_token_is_401(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    token = _auth(dev["accessToken"])
    org = dev["organization"]["slug"]
    secret = client.post(
        f"/v1/orgs/{org}/tokens",
        json={"name": "expired", "kind": "ci", "expiresAt": "2020-01-01T00:00:00Z"},
        headers=token,
    ).json()["secret"]
    res = client.get("/v1/me", headers=_auth(secret))
    assert res.status_code == 401
    assert "expired" in res.json()["error"]["message"].lower()


# --- self-serve MCP tokens (engineers connect their own agents) -------------------------------


def test_engineer_mints_their_own_mcp_token(client: TestClient) -> None:
    owner = _dev_sign_in(client)
    engineer = _dev_sign_in(client)
    org = _new_org(client, owner["accessToken"])
    _add_membership(org["id"], engineer["actor"]["id"], "engineer")

    created = client.post(
        f"/v1/orgs/{org['slug']}/tokens",
        json={"name": "claude-code", "kind": "mcp"},
        headers=_auth(engineer["accessToken"]),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["scopes"] == ["arch:read", "arch:propose", "evidence:read"]
    assert body["createdBy"] == engineer["actor"]["id"]
    assert body["kind"] == "mcp"

    me = client.get("/v1/me", headers=_auth(body["secret"]))
    assert me.status_code == 200
    assert me.json()["actor"]["type"] == "agent"

    ci = client.post(
        f"/v1/orgs/{org['slug']}/tokens",
        json={"name": "actions", "kind": "ci"},
        headers=_auth(engineer["accessToken"]),
    )
    assert ci.status_code == 403
    assert ci.json()["error"]["code"] == "OCTO_ID_403_TOKEN_KIND"

    owner_token = client.post(
        f"/v1/orgs/{org['slug']}/tokens",
        json={"name": "actions", "kind": "ci"},
        headers=_auth(owner["accessToken"]),
    )
    assert owner_token.status_code == 201

    own = client.get(f"/v1/orgs/{org['slug']}/tokens", headers=_auth(engineer["accessToken"]))
    assert [item["name"] for item in own.json()["data"]] == ["claude-code"]
    everything = client.get(f"/v1/orgs/{org['slug']}/tokens", headers=_auth(owner["accessToken"]))
    assert {item["name"] for item in everything.json()["data"]} == {"claude-code", "actions"}

    foreign = client.delete(
        f"/v1/orgs/{org['slug']}/tokens/{owner_token.json()['id']}",
        headers=_auth(engineer["accessToken"]),
    )
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "OCTO_ID_404_TOKEN_NOT_FOUND"

    revoked = client.delete(
        f"/v1/orgs/{org['slug']}/tokens/{body['id']}",
        headers=_auth(engineer["accessToken"]),
    )
    assert revoked.status_code == 204
    assert client.get("/v1/me", headers=_auth(body["secret"])).status_code == 401


def test_viewer_cannot_mint_an_mcp_token(client: TestClient) -> None:
    owner = _dev_sign_in(client)
    viewer = _dev_sign_in(client)
    org = _new_org(client, owner["accessToken"])
    _add_membership(org["id"], viewer["actor"]["id"], "viewer")

    response = client.post(
        f"/v1/orgs/{org['slug']}/tokens",
        json={"name": "nope", "kind": "mcp"},
        headers=_auth(viewer["accessToken"]),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "OCTO_ID_403_ROLE_REQUIRED"


def test_token_can_disable_specific_tools(client: TestClient) -> None:
    dev = _dev_sign_in(client)
    org = dev["organization"]["slug"]
    created = client.post(
        f"/v1/orgs/{org}/tokens",
        json={
            "name": "read-only-scan",
            "kind": "mcp",
            "scopes": ["arch:read", "evidence:read"],
            "disabledTools": ["sandbox_scan", "sandbox_validate"],
        },
        headers=_auth(dev["accessToken"]),
    )
    assert created.status_code == 201, created.text
    assert created.json()["disabledTools"] == ["sandbox_scan", "sandbox_validate"]

    listed = client.get(f"/v1/orgs/{org}/tokens", headers=_auth(dev["accessToken"])).json()["data"]
    row = next(item for item in listed if item["id"] == created.json()["id"])
    assert row["disabledTools"] == ["sandbox_scan", "sandbox_validate"]
