"""GitHub App client: App JWT → installation token → the REST calls the module needs.

Only the App's own credentials are used (no user tokens). Installation tokens are short-lived and
cached in memory until five minutes before expiry; they are never persisted or logged — log lines
carry installation and repository ids, never the token.

Every method maps a GitHub failure to a stable ``OCTO_GIT_5xx_GITHUB`` error so the runner can put
it in the sync report instead of leaking an httpx traceback.
"""

from __future__ import annotations

import asyncio
import base64
import time
from datetime import datetime
from typing import Any

import httpx
import jwt

from app.core.errors import OctopodaError
from app.core.logging import get_logger
from app.modules.git_integration.ports.outbound import (
    CommentRef,
    GitHubAccount,
    GitHubRepository,
    PullRequestRef,
)

log = get_logger(__name__)

TOKEN_SKEW_SECONDS = 300  # refresh this long before GitHub's expiry
JWT_LIFETIME_SECONDS = 540  # GitHub refuses an App JWT older than 10 minutes
JWT_BACKDATE_SECONDS = 60
MAX_PAGES = 10
PER_PAGE = 100
DEFAULT_API_URL = "https://api.github.com"
USER_AGENT = "octopoda-git"


class GitHubError(OctopodaError):
    status_code = 502
    code = "OCTO_GIT_502_GITHUB"


class GitHubAuthError(OctopodaError):
    status_code = 503
    code = "OCTO_GIT_503_GITHUB_AUTH"


class _Token:
    __slots__ = ("expires_at", "value")

    def __init__(self, value: str, expires_at: float) -> None:
        self.value = value
        self.expires_at = expires_at


class GitHubClient:
    """Implements the module's ``GitHubApp`` port plus the write verbs the publisher uses."""

    def __init__(
        self,
        *,
        app_id: int,
        private_key: str,
        api_url: str = DEFAULT_API_URL,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._app_id = app_id
        self._private_key = private_key.replace("\\n", "\n")
        self._api = api_url.rstrip("/")
        self._client = client
        self._timeout = timeout_seconds
        self._tokens: dict[str, _Token] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # -- transport -------------------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        expected: tuple[int, ...] = (200, 201, 204),
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
        }
        try:
            if self._client is not None:
                response = await self._client.request(
                    method, f"{self._api}{path}", headers=headers, json=json, params=params
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.request(
                        method, f"{self._api}{path}", headers=headers, json=json, params=params
                    )
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub is unreachable: {exc.__class__.__name__}", retryable=True) from exc
        if response.status_code in expected:
            return response
        if response.status_code in {401, 403}:
            raise GitHubAuthError(
                "GitHub rejected the App credentials for this installation",
                details={"status": response.status_code},
            )
        message = _message(response)
        raise GitHubError(
            f"GitHub returned HTTP {response.status_code}: {message}",
            retryable=response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR
            or response.status_code == httpx.codes.TOO_MANY_REQUESTS,
            details={"status": response.status_code},
        )

    # -- App authentication ----------------------------------------------------------------------

    def app_jwt(self) -> str:
        now = int(time.time())
        claims = {
            "iat": now - JWT_BACKDATE_SECONDS,
            "exp": now + JWT_LIFETIME_SECONDS,
            "iss": str(self._app_id),
        }
        try:
            return jwt.encode(claims, self._private_key, algorithm="RS256")
        except (ValueError, jwt.PyJWTError) as exc:  # malformed PEM / key
            raise GitHubAuthError("The GitHub App private key is not usable") from exc

    async def installation_token(self, external_id: str) -> str:
        cached = self._tokens.get(external_id)
        if cached is not None and cached.expires_at - TOKEN_SKEW_SECONDS > time.time():
            return cached.value
        lock = self._locks.setdefault(external_id, asyncio.Lock())
        async with lock:
            cached = self._tokens.get(external_id)
            if cached is not None and cached.expires_at - TOKEN_SKEW_SECONDS > time.time():
                return cached.value
            response = await self._request(
                "POST",
                f"/app/installations/{external_id}/access_tokens",
                token=self.app_jwt(),
                expected=(201,),
            )
            data = _json(response)
            token = str(data.get("token") or "")
            if not token:
                raise GitHubAuthError("GitHub returned no installation token")
            self._tokens[external_id] = _Token(token, _expiry(data.get("expires_at")))
            return token

    # -- installations and repositories ----------------------------------------------------------

    async def installations(self) -> list[GitHubAccount]:
        token = self.app_jwt()
        accounts: list[GitHubAccount] = []
        for page in range(1, MAX_PAGES + 1):
            response = await self._request(
                "GET", "/app/installations", token=token, params={"per_page": PER_PAGE, "page": page}
            )
            items = _json_list(response)
            accounts.extend(
                GitHubAccount(
                    external_id=str(item.get("id")),
                    account_login=str((item.get("account") or {}).get("login") or ""),
                    account_type=str((item.get("account") or {}).get("type") or "Organization"),
                    suspended=bool(item.get("suspended_at")),
                )
                for item in items
                if item.get("id") is not None
            )
            if len(items) < PER_PAGE:
                break
        return accounts

    async def repositories(self, external_id: str) -> list[GitHubRepository]:
        token = await self.installation_token(external_id)
        found: list[GitHubRepository] = []
        for page in range(1, MAX_PAGES + 1):
            response = await self._request(
                "GET",
                "/installation/repositories",
                token=token,
                params={"per_page": PER_PAGE, "page": page},
            )
            data = _json(response)
            items = data.get("repositories") or []
            found.extend(_repository(item) for item in items)
            if len(items) < PER_PAGE:
                break
        return found

    async def default_branch(self, external_id: str, full_name: str) -> str | None:
        token = await self.installation_token(external_id)
        try:
            response = await self._request("GET", f"/repos/{full_name}", token=token)
        except GitHubError:
            return None
        return _json(response).get("default_branch") or None

    # -- pull-request comments -------------------------------------------------------------------

    async def create_comment(
        self, *, installation: str, full_name: str, number: int, body: str
    ) -> CommentRef:
        token = await self.installation_token(installation)
        response = await self._request(
            "POST",
            f"/repos/{full_name}/issues/{number}/comments",
            token=token,
            json={"body": body},
            expected=(201,),
        )
        return _comment_ref(response)

    async def update_comment(
        self, *, installation: str, full_name: str, comment_id: str, body: str
    ) -> CommentRef:
        token = await self.installation_token(installation)
        response = await self._request(
            "PATCH",
            f"/repos/{full_name}/issues/comments/{comment_id}",
            token=token,
            json={"body": body},
        )
        return _comment_ref(response)

    # -- branches and pull requests --------------------------------------------------------------

    async def head_sha(self, *, installation: str, full_name: str, branch: str) -> str | None:
        token = await self.installation_token(installation)
        try:
            response = await self._request("GET", f"/repos/{full_name}/git/ref/heads/{branch}", token=token)
        except GitHubError as exc:
            if exc.details.get("status") in {404, 422}:
                return None
            raise
        return str((_json(response).get("object") or {}).get("sha") or "") or None

    async def commit_files(
        self,
        *,
        installation: str,
        full_name: str,
        base_sha: str,
        branch: str,
        files: dict[str, str],
        message: str,
        replace_prefix: str | None = None,
    ) -> str:
        """One commit on top of ``base_sha`` holding every file; the branch is created or moved.

        ``replace_prefix`` makes the folder hold *exactly* ``files``: blobs under it that are not
        in ``files`` are deleted (the managed folder of a two-way sync). Nothing outside it is
        touched. An unchanged tree makes no commit: ``base_sha`` is returned as it is."""
        token = await self.installation_token(installation)
        base = _json(await self._request("GET", f"/repos/{full_name}/git/commits/{base_sha}", token=token))
        base_tree = (base.get("tree") or {}).get("sha")
        entries: list[dict[str, Any]] = []
        if replace_prefix is not None and base_tree:
            prefix = replace_prefix.strip("/") + "/"
            listing = _json(
                await self._request(
                    "GET", f"/repos/{full_name}/git/trees/{base_tree}?recursive=1", token=token
                )
            )
            entries += [
                {"path": item["path"], "mode": "100644", "type": "blob", "sha": None}
                for item in listing.get("tree") or []
                if item.get("type") == "blob"
                and str(item.get("path", "")).startswith(prefix)
                and item["path"] not in files
            ]
        for path, content in sorted(files.items()):
            blob = await self._request(
                "POST",
                f"/repos/{full_name}/git/blobs",
                token=token,
                json={
                    "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
                    "encoding": "base64",
                },
                expected=(201,),
            )
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": _json(blob)["sha"]})
        tree = await self._request(
            "POST",
            f"/repos/{full_name}/git/trees",
            token=token,
            json={"base_tree": base_tree, "tree": entries},
            expected=(201,),
        )
        if _json(tree)["sha"] == base_tree:
            return base_sha  # nothing changed: no empty commit, the branch is left as it is
        commit = await self._request(
            "POST",
            f"/repos/{full_name}/git/commits",
            token=token,
            json={"message": message, "tree": _json(tree)["sha"], "parents": [base_sha]},
            expected=(201,),
        )
        commit_sha = str(_json(commit)["sha"])
        try:
            await self._request(
                "POST",
                f"/repos/{full_name}/git/refs",
                token=token,
                json={"ref": f"refs/heads/{branch}", "sha": commit_sha},
                expected=(201,),
            )
        except GitHubError as exc:
            if exc.details.get("status") != 422:  # noqa: PLR2004 - GitHub's "reference exists"
                raise
            await self._request(
                "PATCH",
                f"/repos/{full_name}/git/refs/heads/{branch}",
                token=token,
                json={"sha": commit_sha, "force": False},
            )
        return commit_sha

    async def open_pull_request(
        self, *, installation: str, full_name: str, head: str, base: str, title: str, body: str
    ) -> PullRequestRef:
        token = await self.installation_token(installation)
        owner = full_name.split("/", 1)[0]
        existing = await self._request(
            "GET",
            f"/repos/{full_name}/pulls",
            token=token,
            params={"head": f"{owner}:{head}", "state": "open"},
        )
        opened = _json_list(existing)
        if opened:
            item = opened[0]
            return PullRequestRef(
                number=int(item["number"]),
                url=item.get("html_url"),
                head_sha=(item.get("head") or {}).get("sha"),
            )
        created = await self._request(
            "POST",
            f"/repos/{full_name}/pulls",
            token=token,
            json={"title": title, "head": head, "base": base, "body": body},
            expected=(201,),
        )
        data = _json(created)
        return PullRequestRef(
            number=int(data["number"]),
            url=data.get("html_url"),
            head_sha=(data.get("head") or {}).get("sha"),
        )

    # -- content ---------------------------------------------------------------------------------

    async def tarball(self, external_id: str, full_name: str, ref: str, *, max_bytes: int) -> bytes:
        """The repository at ``ref`` as a gzipped tarball, aborted beyond ``max_bytes``."""
        token = await self.installation_token(external_id)
        url = f"{self._api}/repos/{full_name}/tarball/{ref or 'HEAD'}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        }
        if self._client is not None:
            return await _download(self._client, url, headers, max_bytes)
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True) as client:
            return await _download(client, url, headers, max_bytes)


async def _download(client: httpx.AsyncClient, url: str, headers: dict[str, str], max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    try:
        async with client.stream("GET", url, headers=headers, follow_redirects=True) as response:
            if response.status_code >= httpx.codes.BAD_REQUEST:
                raise GitHubError(f"GitHub could not archive this repository ({response.status_code})")
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise GitHubError(
                        f"The repository archive is larger than {max_bytes} bytes",
                        code="OCTO_GIT_413_REPOSITORY_TOO_LARGE",
                        status_code=422,
                    )
                chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise GitHubError(f"GitHub is unreachable: {exc.__class__.__name__}", retryable=True) from exc
    return b"".join(chunks)


def _comment_ref(response: httpx.Response) -> CommentRef:
    data = _json(response)
    return CommentRef(id=str(data.get("id") or ""), url=data.get("html_url"))


def _expiry(value: object) -> float:
    """``expires_at`` is ISO 8601; fall back to 50 minutes when it is missing or odd."""
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return time.time() + 3000
    return time.time() + 3000


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise GitHubError("GitHub returned a body that is not JSON") from exc
    if not isinstance(data, dict):
        raise GitHubError("GitHub returned an unexpected payload")
    return data


def _json_list(response: httpx.Response) -> list[dict[str, Any]]:
    try:
        data = response.json()
    except ValueError as exc:
        raise GitHubError("GitHub returned a body that is not JSON") from exc
    if not isinstance(data, list):
        raise GitHubError("GitHub returned an unexpected payload")
    return [item for item in data if isinstance(item, dict)]


def _repository(item: dict[str, Any]) -> GitHubRepository:
    return GitHubRepository(
        full_name=str(item.get("full_name") or ""),
        private=bool(item.get("private")),
        default_branch=str(item.get("default_branch") or "main"),
        pushed_at=item.get("pushed_at"),
    )


def _message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return (response.text or "")[:200]
    if isinstance(data, dict) and data.get("message"):
        return str(data["message"])[:200]
    return (response.text or "")[:200]


__all__ = ["GitHubAuthError", "GitHubClient", "GitHubError"]
