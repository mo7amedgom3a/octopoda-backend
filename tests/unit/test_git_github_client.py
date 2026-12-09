"""The GitHub App client: App JWT, installation-token cache, REST verbs, error mapping."""

from __future__ import annotations

import json as jsonlib
import time
from typing import Any

import httpx
import jwt
import pytest

from app.modules.git_integration.infrastructure.github.client import (
    GitHubAuthError,
    GitHubClient,
    GitHubError,
)

PRIVATE_KEY = """-----BEGIN PRIVATE KEY-----
MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCmfeOkOs8VpDW9
MvuevQDj2Su+MJzKL6dpG7KqPsR5xmAWsjMwmpJHgjNkdQqVNUtPqluS/6GWopqP
QNARqFkChma0zUCG8d9ruw4LKstmxdfIHIAzm2uA5rQCXzu5uG3S1tDc5kJCfzyJ
yL2KPVemThhp/Is6U1de2JyiqXl6LtyGscJXCCaNg1xlg6sf62QAVyK5tSpAHQcg
4kfzQXS6C1zXBAgknL/auGyi8joIdbnz9kP2Vvi8T3sttxA5DEJxYyC1vk/gqJoO
mJUvqhVqBRGgLWaIermiNrooRtnNboukvdnt/yNTjydHfSa2H1pJfU4Z0mZtO0jd
++eT3h1bAgMBAAECggEAEfPLyA75+sC/dVc5/96BahAmF1ab5sacq/NrSyWEKgf/
SciNRysOUDJJ4wXRI6Wg0/Dv+Y8hmAyQfeyPLa2UFiGdPCxQTjy7ypyw4aNhAK6f
Rdn3jkOuo9znLBpOEQiXTv9le2xDWMg/eYabvtGT0erkgbPUOhsidf0FZsS/bzJ8
bs6yXztyFXwynCaJQ00E473Zsu5ce1ouh8OmdInbholv6bVvQ6j612nY/Ptc8u0W
nGELrs6lYC0+WIEx7fHLPwBRySrYxO3ywl2c8lYYzmeGUOWDZ81BEmBjouA3UxtR
vdAMdHptEKBE4dYOhLDWY7ipmrmTbW/7YoEv0sY8gQKBgQDblWOw+faF0IMtNTet
Za0GiI5mB5rM8ekN92pbQ+RBNENqDxAnpn2MwAjSpzPF5BEaBgt16slW9ye6knmI
kaRBaOXYYVMtRIniy1UU1fwidq0gsv+ei77qWY6WwoTOb28UzQBwYOOAc5QtEk+z
FKT1ZlD4Pt/P/uR3IrXiK+uJJQKBgQDCGnD+5AG8uDuXms8tF+o3YOLpr0yepOev
SUTJ/1c1ojIsDLvoeJtLDDf90UYcrl21ziWiYrO8SD+SB0KPzMDu18S9pkRsbFj6
rkmEBekNpLIw9aNJ64OmuT5t23mbxBviIOaUePVTQmtq9vRxTzHtIHROMoxyoHMY
KYapS7aEfwKBgQCdemkRrmLvmxfIn0b781SAwASoBcIuQzvqCUvcgjc70BidAoqK
dSvLepmZQdKulJ7zM+yaN7UHyp9SfePtXs4XHvzgDwSRDXt6DGtLUx/NM6F8NwN+
GCjmdy38zyphxqc6mr862TGvmLRnEp/YBfE8EZH2R1lKGTqOenVI7EiyhQKBgQCd
MC6LrHffrc7MoljeqrxJJpP8LLM+0kqxwAMOFlM4ouZAl/tgcrNIHlgFm4FM3sQS
5CPEEmx9sICSsIBt1aH0ihXQg6Jrr36LW7M7UFIAc3y+e15GEYzm6qMs8gzUYQc3
o+83E5GQYHx+/gjM7hZ/csXdQcBNX7R1P8PGvALN3wKBgF44N+UU8xJUvm4nIpwn
ABXd//G00R2Vo0W8M1ev1DD9CUhheK0AaLqNYXUNcSqVEQNxwIaLSaPI7H81imvV
jwmSlhk08JfptYoI184LbUckdiQtSjf7RHz3C5VSSpNrNE7CryFcIgGKY2xMvZje
aZbD9MMk3XJZPsqJIf7EPg+K
-----END PRIVATE KEY-----
"""

KEY = "-----BEGIN RSA PRIVATE KEY-----\nfake\n-----END RSA PRIVATE KEY-----"


def client_with(handler: object, *, api: str = "https://api.github.test") -> GitHubClient:
    transport = httpx.MockTransport(handler)  # type: ignore[arg-type]
    return GitHubClient(
        app_id=4242,
        private_key=PRIVATE_KEY,
        api_url=api,
        client=httpx.AsyncClient(transport=transport),
    )


# --- App JWT -------------------------------------------------------------------------------------


def test_app_jwt_is_signed_with_the_app_id_and_short_lived() -> None:
    token = client_with(lambda request: httpx.Response(200)).app_jwt()
    claims = jwt.decode(token, options={"verify_signature": False, "verify_exp": False})
    assert claims["iss"] == "4242"
    assert claims["exp"] - claims["iat"] <= 600
    assert claims["iat"] <= int(time.time())


def test_a_broken_private_key_is_reported_not_leaked() -> None:
    client = GitHubClient(app_id=1, private_key=KEY)
    with pytest.raises(GitHubAuthError):
        client.app_jwt()


# --- installation tokens -------------------------------------------------------------------------


async def test_installation_token_is_cached() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.method == "POST"
        assert request.headers["Authorization"].startswith("Bearer ")
        return httpx.Response(
            201,
            json={"token": "ghs_test", "expires_at": "2999-01-01T00:00:00Z"},
        )

    client = client_with(handler)
    first = await client.installation_token("99")
    second = await client.installation_token("99")
    assert first == second == "ghs_test"
    assert calls == ["/app/installations/99/access_tokens"]


async def test_an_expired_installation_token_is_refreshed(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = iter(["first", "second"])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"token": next(tokens), "expires_at": "2999-01-01T00:00:00Z"})

    client = client_with(handler)
    assert await client.installation_token("7") == "first"
    client._tokens["7"].expires_at = time.time()
    assert await client.installation_token("7") == "second"


# --- installations and repositories ---------------------------------------------------------------


async def test_installations_are_read_with_their_account() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/app/installations"
        return httpx.Response(
            200,
            json=[
                {"id": 1, "account": {"login": "acme", "type": "Organization"}},
                {"id": 2, "account": {"login": "octocat", "type": "User"}, "suspended_at": "x"},
            ],
        )

    accounts = await client_with(handler).installations()
    assert [(a.external_id, a.account_login, a.suspended) for a in accounts] == [
        ("1", "acme", False),
        ("2", "octocat", True),
    ]


async def test_repositories_are_paginated_and_mapped() -> None:
    pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        page = int(request.url.params["page"])
        pages.append(page)
        count = 100 if page == 1 else 1
        items = [
            {
                "full_name": f"acme/repo-{page}-{index}",
                "private": index == 0,
                "default_branch": "main",
                "pushed_at": None,
            }
            for index in range(count)
        ]
        return httpx.Response(200, json={"total_count": 101, "repositories": items})

    found = await client_with(handler).repositories("5")
    assert len(found) == 101
    assert pages == [1, 2]
    assert found[0] == found[0].__class__(
        full_name="acme/repo-1-0", private=True, default_branch="main", pushed_at=None
    )


async def test_a_missing_resource_is_a_gateway_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    client = client_with(handler)
    with pytest.raises(GitHubError) as raised:
        await client._request("GET", "/repos/acme/x", token="test-token")  # noqa: S106 - test value
    assert raised.value.status_code == 502
    assert raised.value.retryable is False


async def test_forbidden_is_auth_and_server_errors_are_retryable() -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "Resource not accessible by integration"})

    with pytest.raises(GitHubAuthError):
        await client_with(forbidden)._request("GET", "/x", token="test-token")  # noqa: S106

    def boom(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "oops"})

    with pytest.raises(GitHubError) as raised:
        await client_with(boom)._request("GET", "/x", token="test-token")  # noqa: S106
    assert raised.value.retryable is True


# --- tarball -------------------------------------------------------------------------------------


async def test_the_archive_download_is_capped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        assert request.url.path == "/repos/acme/infra/tarball/main"
        return httpx.Response(200, content=b"x" * 100)

    client = client_with(handler)
    with pytest.raises(GitHubError) as raised:
        await client.tarball("5", "acme/infra", "main", max_bytes=10)
    assert raised.value.code == "OCTO_GIT_413_REPOSITORY_TOO_LARGE"


# --- branches and pull requests ------------------------------------------------------------------


async def test_commit_files_sends_base64_blobs() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        payload = jsonlib.loads(request.content or b"{}")
        if request.url.path.endswith("/git/blobs"):
            captured.append(payload)
            return httpx.Response(201, json={"sha": "blob"})
        return _commit_route(request)

    await client_with(handler).commit_files(
        installation="5",
        full_name="acme/infra",
        base_sha="base123",
        branch="octopoda/fix",
        files={"main.tf": "x"},
        message="fix",
    )
    assert captured and captured[0]["encoding"] == "base64"
    assert captured[0]["content"] == "eA=="  # base64('x')


def _commit_route(request: httpx.Request) -> httpx.Response:
    routes = (
        ("/git/commits/base123", 200, {"sha": "base123", "tree": {"sha": "tree0"}}),
        ("/git/blobs", 201, {"sha": "blob"}),
        ("/git/trees", 201, {"sha": "tree1"}),
        ("/git/commits", 201, {"sha": "commit1"}),
        ("/git/refs", 201, {"ref": "refs/heads/octopoda/fix"}),
    )
    for suffix, status, body in routes:
        if request.url.path.endswith(suffix):
            return httpx.Response(status, json=body)
    return httpx.Response(404, json={"message": "unexpected"})


async def test_commit_files_builds_one_commit_and_creates_the_branch() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        return _commit_route(request)

    sha = await client_with(handler).commit_files(
        installation="5",
        full_name="acme/infra",
        base_sha="base123",
        branch="octopoda/fix",
        files={"main.tf": "x", "modules/net/vpc.tf": "y"},
        message="fix",
    )
    assert sha == "commit1"
    assert seen[-1] == ("POST", "/repos/acme/infra/git/refs")
    methods = [method for method, _ in seen]
    assert methods == [
        "POST",
        "GET",
        "POST",
        "POST",
        "POST",
        "POST",
        "POST",
    ]  # token, commit, 2 blobs, tree, commit, ref


async def test_an_existing_branch_is_fast_forwarded() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        if "/git/refs/heads/" in request.url.path:
            calls.append(f"patch:{request.method}")
            return httpx.Response(200, json={"ref": "refs/heads/octopoda/fix"})
        if request.url.path.endswith("/git/refs"):
            calls.append("ref")
            return httpx.Response(422, json={"message": "Reference already exists"})
        return _commit_route(request)

    sha = await client_with(handler).commit_files(
        installation="5",
        full_name="acme/infra",
        base_sha="base123",
        branch="octopoda/fix",
        files={"main.tf": "x"},
        message="fix",
    )
    assert sha == "commit1"
    assert calls == ["ref", "patch:PATCH"]


async def test_an_open_pull_request_for_the_branch_is_reused() -> None:
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        if request.method == "GET" and request.url.path.endswith("/pulls"):
            assert request.url.params["head"] == "acme:octopoda/fix"
            return httpx.Response(
                200,
                json=[{"number": 41, "html_url": "https://github.test/pull/41", "head": {"sha": "c1"}}],
            )
        posts.append(request.url.path)
        return httpx.Response(201, json={"number": 42, "html_url": "https://github.test/pull/42"})

    ref = await client_with(handler).open_pull_request(
        installation="5",
        full_name="acme/infra",
        head="octopoda/fix",
        base="main",
        title="t",
        body="b",
    )
    assert (ref.number, ref.url) == (41, "https://github.test/pull/41")
    assert posts == []


async def test_an_absent_pull_request_is_created() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(
            201, json={"number": 42, "html_url": "https://github.test/pull/42", "head": {"sha": "c1"}}
        )

    ref = await client_with(handler).open_pull_request(
        installation="5",
        full_name="acme/infra",
        head="octopoda/fix",
        base="main",
        title="t",
        body="b",
    )
    assert (ref.number, ref.head_sha) == (42, "c1")


async def test_the_head_of_a_branch_is_read_or_absent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2999-01-01T00:00:00Z"})
        if request.url.path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "a" * 40}})
        return httpx.Response(404, json={"message": "Not Found"})

    client = client_with(handler)
    assert await client.head_sha(installation="5", full_name="acme/infra", branch="main") == "a" * 40
    assert await client.head_sha(installation="5", full_name="acme/infra", branch="gone") is None
