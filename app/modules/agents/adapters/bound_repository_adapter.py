"""``BoundRepositoryBackend`` over git_integration's ``RepoSnapshotPort`` (the GitHub App).

The agents read the architecture's bound repository — private ones included — in the same shape
as the public inspector (``infrastructure/github_repository.py``), plus the infrastructure-as-code
``inventory`` and excerpts of the non-Terraform IaC (design input). Bounded so the whole result
fits a fenced prompt block (``fence_facts`` truncates silently past 12 KB).
"""

from __future__ import annotations

import posixpath
from uuid import UUID

from app.modules.agents.ports.outbound import JsonDict
from app.modules.git_integration.ports.inbound import BoundRepositorySnapshot, RepoSnapshotPort
from app.shared.repo_inventory import DATABASES, FRAMEWORKS, match_technologies

MAX_FILES = 8
MAX_EXCERPT_CHARS = 1_500
MAX_TOTAL_CHARS = 8_000
MAX_PATHS = 120
_MANIFESTS = (
    "package.json",
    "requirements.txt",
    "pyproject.toml",
    "go.mod",
    "pom.xml",
    "composer.json",
    "gemfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "dockerfile",
)
_DEPLOYMENT_FILES = frozenset(
    {"dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
)
_ENTRYPOINTS = ("app.py", "main.py", "manage.py", "server.js", "index.js", "main.go")


class GitBoundRepository:
    def __init__(self, snapshots: RepoSnapshotPort) -> None:
        self._snapshots = snapshots

    async def describe(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        snapshot = await self._snapshots.snapshot(org_id, architecture_id)
        return None if snapshot is None else describe_snapshot(snapshot)


def describe_snapshot(snapshot: BoundRepositorySnapshot) -> JsonDict:
    """The inspector-shaped summary of a bound repository commit (pure)."""
    inventory = dict(snapshot.inventory)
    app = inventory.get("app") or {}
    files = _excerpts(snapshot, inventory)
    readme = next((item["content"] for item in files if item["path"].lower().startswith("readme")), "")
    technologies = match_technologies("\n".join(item["content"] for item in files)) or list(
        app.get("technologies") or []
    )
    frameworks = [name for name in technologies if name in FRAMEWORKS]
    databases = [name for name in technologies if name in DATABASES]
    overview = f"{snapshot.full_name} @ {snapshot.branch}. {inventory.get('summary', '')}".strip()
    url = f"https://github.com/{snapshot.full_name}" if snapshot.provider == "github" else ""
    return {
        "fullName": snapshot.full_name,
        "url": url,
        "source": "bound",
        "provider": snapshot.provider,
        "description": readme.strip().splitlines()[0][:300] if readme.strip() else "",
        "defaultBranch": snapshot.branch,
        "commitSha": snapshot.commit_sha,
        "rootPath": snapshot.root_path,
        "primaryLanguage": (app.get("languages") or [None])[0],
        "fileCount": len(snapshot.tree),
        "paths": _paths(snapshot.tree),
        "files": files,
        "profile": {
            "overview": overview,
            "technologies": technologies,
            "frameworks": frameworks,
            "databases": databases,
            "assetDirectories": [f"{name}/" for name in app.get("assetDirectories") or []],
            "deploymentFiles": [
                item["path"]
                for item in files
                if posixpath.basename(item["path"]).lower() in _DEPLOYMENT_FILES
            ],
        },
        "inventory": inventory,
        "warnings": [] if not inventory.get("truncated") else ["The infrastructure inventory was truncated."],
    }


def _excerpts(snapshot: BoundRepositorySnapshot, inventory: JsonDict) -> list[dict[str, str]]:
    """README, manifests, entrypoints, then the non-Terraform IaC files (design input)."""
    by_lower = {path.lower(): path for path in snapshot.files}
    chosen: list[str] = []

    def add(path: str | None) -> None:
        if path and path in snapshot.files and path not in chosen and len(chosen) < MAX_FILES:
            chosen.append(path)

    add(next((by_lower[name] for name in sorted(by_lower) if name.startswith("readme")), None))
    for name in _MANIFESTS:
        add(by_lower.get(name))
    for stack in inventory.get("stacks") or []:
        if not stack.get("importable") and stack.get("type") not in {"dockerfile", "ci"}:
            add(next(iter(stack.get("files") or []), None))
    for path in sorted(snapshot.files, key=lambda value: value.count("/")):
        if posixpath.basename(path).lower() in _ENTRYPOINTS and path.count("/") <= 2:  # noqa: PLR2004
            add(path)
    files: list[dict[str, str]] = []
    used = 0
    for path in chosen:
        remaining = MAX_TOTAL_CHARS - used
        if remaining <= 0:
            break
        excerpt = snapshot.files[path][: min(MAX_EXCERPT_CHARS, remaining)]
        files.append({"path": path, "content": excerpt})
        used += len(excerpt)
    return files


def _paths(tree: tuple[str, ...]) -> list[str]:
    paths = [path for path in tree if all(not part.startswith(".") for part in path.split("/"))]
    return sorted(paths, key=lambda path: (path.count("/"), path))[:MAX_PATHS]


__all__ = ["GitBoundRepository", "describe_snapshot"]
