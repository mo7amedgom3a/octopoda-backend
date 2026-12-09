"""Mock repository source: fixture directories served as Git repositories.

``octopoda-examples/<name>`` maps to ``<root>/<name>`` (default: the backend's ``examples/``). The
tree and the text files are pulled repo-wide (bounded), so a plan root that references a local
module resolves; the Terraform inputs under the root are returned re-rooted for the scanners and the
importer, exactly like a real source. The commit SHA is the SHA-1 of the pulled text tree: the same
content is the same "commit".
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from app.modules.git_integration.ports.outbound import RepoSnapshot

OWNER = "octopoda-examples"
DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "examples"
TERRAFORM_SUFFIXES = (".tf", ".tfvars")
TERRAFORM_NAMES = (".terraform.lock.hcl",)
TEXT_SUFFIXES = (
    ".tf",
    ".tfvars",
    ".hcl",
    ".yaml",
    ".yml",
    ".json",
    ".md",
    ".txt",
    ".sh",
    ".py",
    ".js",
    ".ts",
    ".go",
    ".tofu",
    ".toml",
    ".mod",
    ".gradle",
    ".xml",
    ".template",
    ".cfg",
    ".ini",
)
TEXT_NAMES = ("Dockerfile", "Makefile", ".env.example", ".gitignore", "Pipfile", "Gemfile", "Procfile")
SKIP_DIRS = {".git", ".terraform", "node_modules", ".venv", "__pycache__"}
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 500
MAX_TREE = 5_000


class RepoNotFoundError(LookupError):
    pass


class MockRepoSource:
    provider = "mock"

    def __init__(self, root: Path = DEFAULT_ROOT) -> None:
        self._root = root.resolve()

    async def repositories(self) -> list[str]:
        return await asyncio.to_thread(self._repositories)

    async def exists(self, full_name: str) -> bool:
        return full_name in await self.repositories()

    async def fetch(
        self,
        full_name: str,
        *,
        ref: str = "",
        branch: str = "main",
        root_path: str = ".",
        installation: str | None = None,  # fixtures have no App installation
    ) -> RepoSnapshot:
        # ``ref`` (a commit SHA) is irrelevant for fixtures: the working tree is the commit.
        return await asyncio.to_thread(self._fetch, full_name, branch, root_path)

    # -- internals -------------------------------------------------------------------------------

    def _repositories(self) -> list[str]:
        if not self._root.is_dir():
            return []
        return sorted(
            f"{OWNER}/{child.name}"
            for child in self._root.iterdir()
            if child.is_dir() and any(child.glob("*.tf"))
        )

    def _fetch(self, full_name: str, branch: str, root_path: str) -> RepoSnapshot:
        repo, base = self._resolve(full_name, root_path)
        tree, text, skipped = _walk(repo)
        terraform = _terraform(base, repo, skipped)
        digest = hashlib.sha1()  # noqa: S324 - a content id, like a Git object id, not security
        for relative, content in text.items():
            digest.update(relative.encode())
            digest.update(b"\0")
            digest.update(content.encode())
            digest.update(b"\0")
        return RepoSnapshot(
            full_name=full_name,
            branch=branch,
            commit_sha=digest.hexdigest(),
            root_path=root_path or ".",
            files=text,
            terraform_files=terraform,
            tree=tuple(tree),
            skipped=tuple(skipped),
        )

    def _resolve(self, full_name: str, root_path: str) -> tuple[Path, Path]:
        owner, _, name = full_name.partition("/")
        if owner != OWNER or not name or "/" in name or name.startswith("."):
            raise RepoNotFoundError(full_name)
        repo = (self._root / name).resolve()
        base = (repo / (root_path or ".")).resolve()
        if (
            not repo.is_dir()
            or not repo.is_relative_to(self._root)
            or not base.is_relative_to(repo)
            or not base.is_dir()
        ):
            raise RepoNotFoundError(full_name)
        return repo, base


def _walk(repo: Path) -> tuple[list[str], dict[str, str], list[str]]:
    """Every path in the tree (bounded) plus the text files a sandbox can hold."""
    tree: list[str] = []
    text: dict[str, str] = {}
    skipped: list[str] = []
    for path in sorted(repo.rglob("*")):
        relative = path.relative_to(repo).as_posix()
        if any(part in SKIP_DIRS for part in path.relative_to(repo).parts) or not path.is_file():
            continue
        if len(tree) >= MAX_TREE:
            skipped.append(relative)
            continue
        tree.append(relative)
        if not _is_text(relative):
            continue
        if path.stat().st_size > MAX_FILE_BYTES or len(text) >= MAX_FILES:
            skipped.append(relative)
            continue
        text[relative] = path.read_text(encoding="utf-8", errors="replace")
    return tree, text, skipped


def _terraform(base: Path, repo: Path, skipped: list[str]) -> dict[str, str]:
    """The Terraform inputs under the plan root, re-rooted (what the scanners and importer read)."""
    found: dict[str, str] = {}
    for path in sorted(base.rglob("*")):
        relative = path.relative_to(base).as_posix()
        if not path.is_file() or any(part in SKIP_DIRS for part in path.relative_to(base).parts):
            continue
        if not (path.name.endswith(TERRAFORM_SUFFIXES) or path.name in TERRAFORM_NAMES):
            continue
        if path.stat().st_size > MAX_FILE_BYTES or len(found) >= MAX_FILES:
            skipped.append(path.relative_to(repo).as_posix())
            continue
        found[relative] = path.read_text(encoding="utf-8", errors="replace")
    return found


def _is_text(relative: str) -> bool:
    name = relative.rsplit("/", 1)[-1]
    return name.endswith(TEXT_SUFFIXES) or name in TEXT_NAMES


__all__ = ["OWNER", "MockRepoSource", "RepoNotFoundError"]
