"""Mock repository source: fixture directories served as Git repositories.

``octopoda-examples/<name>`` maps to ``<root>/<name>`` (default: the backend's ``examples/``). Only
Terraform inputs are pulled; the commit SHA is the SHA-1 of the pulled tree, so the same content is
the same "commit" and an edited fixture is a new one. Replaced by the GitHub App source in phase 2;
the ``RepoSource`` contract stays the same.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from app.modules.git_integration.ports.outbound import RepoSnapshot

OWNER = "octopoda-examples"
DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "examples"
INCLUDE_SUFFIXES = (".tf", ".tfvars")
INCLUDE_NAMES = (".terraform.lock.hcl",)
SKIP_DIRS = {".terraform", ".git", "node_modules"}
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 500


class RepoNotFoundError(LookupError):
    pass


class MockRepoSource:
    provider = "mock"

    def __init__(self, root: Path = DEFAULT_ROOT) -> None:
        self._root = root.resolve()

    def repositories(self) -> list[str]:
        if not self._root.is_dir():
            return []
        return sorted(
            f"{OWNER}/{child.name}"
            for child in self._root.iterdir()
            if child.is_dir() and any(child.glob("*.tf"))
        )

    async def exists(self, full_name: str) -> bool:
        return full_name in self.repositories()

    async def fetch(self, full_name: str, *, branch: str, root_path: str) -> RepoSnapshot:
        return await asyncio.to_thread(self._fetch, full_name, branch, root_path)

    def _fetch(self, full_name: str, branch: str, root_path: str) -> RepoSnapshot:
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
        files: dict[str, str] = {}
        skipped: list[str] = []
        for path in sorted(base.rglob("*")):
            relative = path.relative_to(base).as_posix()
            if not path.is_file() or any(part in SKIP_DIRS for part in path.relative_to(base).parts):
                continue
            if not (path.name.endswith(INCLUDE_SUFFIXES) or path.name in INCLUDE_NAMES):
                continue
            if path.stat().st_size > MAX_FILE_BYTES or len(files) >= MAX_FILES:
                skipped.append(relative)
                continue
            files[relative] = path.read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha1()  # noqa: S324 - a content id, like a Git object id, not security
        for relative, content in files.items():
            digest.update(relative.encode())
            digest.update(b"\0")
            digest.update(content.encode())
            digest.update(b"\0")
        return RepoSnapshot(
            full_name=full_name,
            branch=branch,
            commit_sha=digest.hexdigest(),
            root_path=root_path or ".",
            files=files,
            skipped=tuple(skipped),
        )


__all__ = ["OWNER", "MockRepoSource", "RepoNotFoundError"]
