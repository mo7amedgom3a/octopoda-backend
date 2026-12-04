"""Bounded, read-only inspection of public GitHub repositories."""

from __future__ import annotations

import base64
import binascii
import re
from urllib.parse import quote, urlsplit

import httpx

from app.modules.agents.ports.outbound import JsonDict

_OWNER_REPO = re.compile(r"^[A-Za-z0-9_.-]+$")
_REPOSITORY_PATH_PARTS = 2
_MAX_ENTRYPOINT_DEPTH = 3
_HTTP_NOT_FOUND = 404
_HTTP_FORBIDDEN = 403
_HTTP_TOO_MANY_REQUESTS = 429
_MAX_FILES = 6
_MAX_FILE_SIZE = 100_000
_MAX_EXCERPT_CHARS = 2_500
_MAX_TOTAL_CHARS = 9_000
_METADATA_FILES = {
    "cargo.toml",
    "composer.json",
    "docker-compose.yml",
    "docker-compose.yaml",
    "dockerfile",
    "go.mod",
    "package.json",
    "pom.xml",
    "pyproject.toml",
    "requirements.txt",
    "serverless.yml",
    "serverless.yaml",
}
_ENTRYPOINTS = {
    "app.py",
    "index.js",
    "main.go",
    "main.py",
    "manage.py",
    "server.js",
}
_TECHNOLOGIES = (
    ("Flask", re.compile(r"\bflask\b", re.IGNORECASE)),
    ("Django", re.compile(r"\bdjango\b", re.IGNORECASE)),
    ("FastAPI", re.compile(r"\bfastapi\b", re.IGNORECASE)),
    ("React", re.compile(r"\breact\b", re.IGNORECASE)),
    (
        "Next.js",
        re.compile(
            r"\bnext\.js\b|[\"']next[\"']\s*:|\bnext\s+(?:dev|build|start)\b",
            re.IGNORECASE,
        ),
    ),
    ("Vue", re.compile(r"\bvue(?:\.js)?\b", re.IGNORECASE)),
    ("Express", re.compile(r"\bexpress\b", re.IGNORECASE)),
    ("MySQL", re.compile(r"\bmysql\b|pymysql", re.IGNORECASE)),
    ("PostgreSQL", re.compile(r"\bpostgres(?:ql)?\b|psycopg", re.IGNORECASE)),
    ("SQLite", re.compile(r"\bsqlite\b", re.IGNORECASE)),
    ("MongoDB", re.compile(r"\bmongodb\b|pymongo", re.IGNORECASE)),
    ("Docker Compose", re.compile(r"docker[- ]compose|compose\.ya?ml", re.IGNORECASE)),
)


def _repository_parts(url: str) -> tuple[str, str] | None:
    value = url.strip().rstrip(".,;:!?)]}\"'")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or hostname not in {"github.com", "www.github.com"}
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != _REPOSITORY_PATH_PARTS:
        return None
    owner, repository = parts
    if repository.endswith(".git"):
        repository = repository[:-4]
    if (
        not owner
        or not repository
        or owner in {".", ".."}
        or repository in {".", ".."}
        or not _OWNER_REPO.fullmatch(owner)
        or not _OWNER_REPO.fullmatch(repository)
    ):
        return None
    return owner, repository


def _candidate_paths(tree: list[JsonDict]) -> list[JsonDict]:
    blobs = [
        item
        for item in tree
        if item.get("type") == "blob"
        and isinstance(item.get("path"), str)
        and all(not part.startswith(".") for part in str(item["path"]).lower().split("/"))
        and all(not part.startswith(".env") for part in str(item["path"]).lower().split("/"))
    ]
    root = {str(item["path"]).lower(): item for item in blobs if "/" not in str(item["path"])}
    selected: list[JsonDict] = []

    def add(item: JsonDict | None) -> None:
        if item is None or item in selected or len(selected) >= _MAX_FILES:
            return
        size = item.get("size")
        if isinstance(size, int) and size <= _MAX_FILE_SIZE:
            selected.append(item)

    for name in sorted(root):
        if name.startswith("readme"):
            add(root[name])
            break
    for filename in sorted(_METADATA_FILES):
        add(root.get(filename))
    for item in sorted(blobs, key=lambda value: str(value["path"]).count("/")):
        path = str(item["path"])
        if (
            path.lower().split("/")[-1] in _ENTRYPOINTS
            and len(path.split("/")) <= _MAX_ENTRYPOINT_DEPTH
        ):
            add(item)
    return selected


def _profile(metadata: JsonDict, tree: list[JsonDict], files: list[JsonDict]) -> JsonDict:
    text = "\n".join(
        [str(metadata.get("description") or ""), *(str(item["content"]) for item in files)]
    )
    technologies = [name for name, pattern in _TECHNOLOGIES if pattern.search(text)]
    paths = [str(item.get("path") or "") for item in tree]
    assets = [
        directory
        for directory in ("images/", "static/", "public/")
        if any(path.startswith(directory) for path in paths)
    ]
    frameworks = [
        name
        for name in technologies
        if name in {"Flask", "Django", "FastAPI", "React", "Next.js", "Vue", "Express"}
    ]
    databases = [
        name for name in technologies if name in {"MySQL", "PostgreSQL", "SQLite", "MongoDB"}
    ]
    description = str(metadata.get("description") or "").strip()
    overview = f"{metadata.get('full_name', 'Repository')}"
    if description:
        overview += f": {description}"
    stack = ", ".join(technologies)
    if stack:
        overview += f". Detected stack: {stack}."
    if frameworks and databases:
        overview += f" Application frameworks: {', '.join(frameworks)}; data stores: {', '.join(databases)}."
    if assets:
        overview += f" Static asset directories: {', '.join(assets)}."
    return {
        "overview": overview,
        "technologies": technologies,
        "frameworks": frameworks,
        "databases": databases,
        "assetDirectories": assets,
        "deploymentFiles": [
            str(item["path"])
            for item in files
            if str(item["path"]).lower() in {"docker-compose.yml", "docker-compose.yaml", "dockerfile"}
        ],
    }


class GitHubRepositoryInspector:
    """Fetch metadata, a bounded file tree and selected text files using GitHub's public API."""

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def inspect(self, url: str) -> JsonDict:
        parts = _repository_parts(url)
        if parts is None:
            return _error(
                "OCTO_AGENT_422_REPOSITORY_URL",
                "Use a public repository URL in the form https://github.com/owner/repository.",
            )
        owner, repository = parts
        base = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(repository, safe='')}"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "Octopoda-Repository-Analyzer",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        client = self._client or httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=5.0))
        owns_client = self._client is None
        try:
            metadata, tree, truncated = await self._metadata_and_tree(client, base, headers)
            candidates = _candidate_paths(tree)
            files, warnings = await self._read_files(
                client, base, headers, metadata["default_branch"], candidates
            )
            profile = _profile(metadata, tree, files)
            if truncated:
                warnings.append("GitHub truncated the file tree; only the returned portion was inspected.")
            if not files:
                warnings.append("No supported text manifests or entrypoint files were found.")
            return {
                "fullName": metadata["full_name"],
                "url": f"https://github.com/{metadata['full_name']}",
                "description": str(metadata.get("description") or "")[:500],
                "defaultBranch": metadata["default_branch"],
                "primaryLanguage": metadata.get("language"),
                "fileCount": len(tree),
                "files": files,
                "profile": profile,
                "warnings": warnings,
            }
        except _InspectionError as exc:
            return _error(exc.code, exc.message)
        except httpx.HTTPStatusError as exc:
            return _error(
                "OCTO_AGENT_502_GITHUB",
                f"GitHub could not provide repository data (HTTP {exc.response.status_code}).",
            )
        except (httpx.TimeoutException, httpx.NetworkError):
            return _error("OCTO_AGENT_502_GITHUB", "GitHub could not be reached to inspect this repository.")
        finally:
            if owns_client:
                await client.aclose()

    async def _metadata_and_tree(
        self, client: httpx.AsyncClient, base: str, headers: dict[str, str]
    ) -> tuple[JsonDict, list[JsonDict], bool]:
        metadata = _response_json(await client.get(base, headers=headers))
        branch = metadata.get("default_branch")
        full_name = metadata.get("full_name")
        if not isinstance(branch, str) or not isinstance(full_name, str):
            raise _InspectionError(
                "OCTO_AGENT_502_GITHUB",
                "GitHub returned incomplete repository metadata.",
            )
        tree_payload = _response_json(
            await client.get(
                f"{base}/git/trees/{quote(branch, safe='')}",
                params={"recursive": "1"},
                headers=headers,
            )
        )
        raw_tree = tree_payload.get("tree")
        if not isinstance(raw_tree, list):
            raise _InspectionError(
                "OCTO_AGENT_502_GITHUB",
                "GitHub returned an invalid repository file tree.",
            )
        tree = [item for item in raw_tree if isinstance(item, dict)]
        return metadata, tree, bool(tree_payload.get("truncated"))

    async def _read_files(
        self,
        client: httpx.AsyncClient,
        base: str,
        headers: dict[str, str],
        branch: str,
        candidates: list[JsonDict],
    ) -> tuple[list[JsonDict], list[str]]:
        files: list[JsonDict] = []
        warnings: list[str] = []
        used_chars = 0
        for item in candidates:
            path = str(item["path"])
            response = await client.get(
                f"{base}/contents/{quote(path, safe='/')}",
                params={"ref": branch},
                headers=headers,
            )
            if response.status_code == _HTTP_NOT_FOUND:
                warnings.append(f"Could not read {path}; it may have changed during inspection.")
                continue
            payload = _response_json(response)
            content, warning = _decode_file(payload, path)
            if warning is not None:
                warnings.append(warning)
                continue
            remaining = _MAX_TOTAL_CHARS - used_chars
            if remaining <= 0:
                break
            excerpt = content[: min(_MAX_EXCERPT_CHARS, remaining)]
            files.append({"path": path, "content": excerpt})
            used_chars += len(excerpt)
        return files, warnings


class _InspectionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _response_json(response: httpx.Response) -> JsonDict:
    if response.status_code == _HTTP_NOT_FOUND:
        raise _InspectionError("OCTO_AGENT_404_REPOSITORY", "The public GitHub repository was not found.")
    if response.status_code in {_HTTP_FORBIDDEN, _HTTP_TOO_MANY_REQUESTS}:
        raise _InspectionError(
            "OCTO_AGENT_429_GITHUB",
            "GitHub rate-limited the repository request. Try again later.",
        )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise _InspectionError("OCTO_AGENT_502_GITHUB", "GitHub returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise _InspectionError("OCTO_AGENT_502_GITHUB", "GitHub returned an invalid response.")
    return payload


def _decode_file(payload: JsonDict, path: str) -> tuple[str, str | None]:
    encoded = payload.get("content")
    if payload.get("encoding") != "base64" or not isinstance(encoded, str):
        return "", f"Skipped {path}; GitHub did not return plain text."
    try:
        content = base64.b64decode("".join(encoded.split()), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return "", f"Skipped {path}; it is not UTF-8 text."
    return content, None


def _error(code: str, message: str) -> JsonDict:
    return {"error": {"code": code, "message": message}}


__all__ = ["GitHubRepositoryInspector"]
