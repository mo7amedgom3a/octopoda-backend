"""The GitHub App ``RepoSource``: one commit of a bound repository, bounded and safe.

Content comes from GitHub's tarball endpoint (one request per sync, no clone, nothing persisted).
Extraction is defensive — the archive is untrusted: no symlinks, no absolute or ``..`` paths, no
``.git``/``.terraform``/``node_modules``, per-file and total caps. Only text files are kept; the
Terraform inputs under the plan root are returned re-rooted for the scanners and the importer.
"""

from __future__ import annotations

import io
import posixpath
import re
import tarfile

from app.core.logging import get_logger
from app.modules.git_integration.infrastructure.github.client import GitHubClient, GitHubError
from app.modules.git_integration.ports.outbound import RepoSnapshot

log = get_logger(__name__)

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
SKIP_DIRS = {".git", ".terraform", "node_modules", ".venv", "__pycache__", "vendor"}
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 500
MAX_TREE = 5_000
MAX_TEXT_BYTES = 5 * 1024 * 1024
DEFAULT_ARCHIVE_BYTES = 40 * 1024 * 1024
MIN_ARCHIVE_PARTS = 2  # '<top-dir>/<path>'
_SHA = re.compile(r"^[0-9a-f]{40}$")
_TARBALL_SHA = re.compile(r"-([0-9a-f]{40})$")


class GitHubRepoSource:
    provider = "github"

    def __init__(self, client: GitHubClient, *, max_archive_bytes: int = DEFAULT_ARCHIVE_BYTES) -> None:
        self._client = client
        self._max_archive_bytes = max_archive_bytes

    async def repositories(self) -> list[str]:
        found: list[str] = []
        for account in await self._client.installations():
            for repository in await self._client.repositories(account.external_id):
                if repository.full_name not in found:
                    found.append(repository.full_name)
        return sorted(found)

    async def exists(self, full_name: str) -> bool:
        return full_name in await self.repositories()

    async def fetch(
        self,
        full_name: str,
        *,
        ref: str = "",
        branch: str = "main",
        root_path: str = ".",
        installation: str | None = None,
    ) -> RepoSnapshot:
        if not installation:
            raise LookupError(f"{full_name}: no GitHub App installation is bound")
        archive = await self._client.tarball(
            installation, full_name, ref or branch, max_bytes=self._max_archive_bytes
        )
        return extract_snapshot(
            archive,
            full_name=full_name,
            ref=ref,
            branch=branch,
            root_path=root_path,
        )


def extract_snapshot(
    archive: bytes, *, full_name: str, ref: str, branch: str, root_path: str
) -> RepoSnapshot:
    """Read a GitHub tarball into a bounded ``RepoSnapshot`` (pure; also used by tests)."""
    root = _clean_root(root_path)
    tree: list[str] = []
    text: dict[str, str] = {}
    terraform: dict[str, str] = {}
    skipped: list[str] = []
    total = 0
    commit_sha = ref if _SHA.match(ref or "") else ""
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                if not member.isreg():
                    if member.issym() or member.islnk():
                        skipped.append(member.name[:200])  # links are never followed
                    continue
                relative = _relative_name(member)
                if relative is None:
                    skipped.append(member.name[:200])
                    continue
                commit_sha = commit_sha or _sha_of_tarball(member.name)
                if len(tree) >= MAX_TREE:
                    skipped.append(relative)
                    continue
                tree.append(relative)
                if not _is_text(relative):
                    continue
                if member.size > MAX_FILE_BYTES or len(text) >= MAX_FILES or total >= MAX_TEXT_BYTES:
                    skipped.append(relative)
                    continue
                handle = tar.extractfile(member)
                if handle is None:  # pragma: no cover - tarfile guarantees it for regular files
                    skipped.append(relative)
                    continue
                content = handle.read().decode("utf-8", "replace")
                total += len(content)
                text[relative] = content
                if _under(relative, root) and _is_terraform(relative):
                    terraform[_reroot(relative, root)] = content
    except (tarfile.TarError, OSError) as exc:
        raise GitHubError(f"The repository archive could not be read: {exc.__class__.__name__}") from exc
    if not tree:
        raise GitHubError(f"The repository {full_name!r} has no files at {ref or branch}")
    return RepoSnapshot(
        full_name=full_name,
        branch=branch,
        commit_sha=commit_sha,
        root_path=root_path or ".",
        files=text,
        terraform_files=terraform,
        tree=tuple(tree),
        skipped=tuple(skipped),
    )


def _clean_root(root_path: str) -> str:
    value = (root_path or ".").strip()
    if value.startswith("/"):
        raise LookupError("the root path must stay inside the repository")
    root = value.strip("/")
    if not root or root == ".":
        return ""
    if root.startswith("..") or "/../" in f"/{root}/" or "\\" in root:
        raise LookupError("the root path must stay inside the repository")
    return root


def _relative_name(member: tarfile.TarInfo) -> str | None:
    """The path under the archive's single top-level directory, or ``None`` when unsafe."""
    name = member.name.replace("\\", "/")
    if name.startswith("/") or any(part in {"", ".."} for part in name.split("/")):
        return None
    parts = name.split("/")
    if len(parts) < MIN_ARCHIVE_PARTS:
        return None
    parts = parts[1:]  # drop 'owner-repo-sha/'
    if any(part in SKIP_DIRS for part in parts):
        return None
    return posixpath.normpath("/".join(parts))


def _sha_of_tarball(name: str) -> str:
    top = name.split("/", 1)[0]
    match = _TARBALL_SHA.search(top)
    return match.group(1) if match else ""


def _under(relative: str, root: str) -> bool:
    return not root or relative == root or relative.startswith(f"{root}/")


def _reroot(relative: str, root: str) -> str:
    if not root or relative == root:
        return posixpath.basename(relative) if root else relative
    return relative[len(root) + 1 :]


def _is_terraform(relative: str) -> bool:
    name = relative.rsplit("/", 1)[-1]
    return name.endswith(TERRAFORM_SUFFIXES) or name in TERRAFORM_NAMES


def _is_text(relative: str) -> bool:
    name = relative.rsplit("/", 1)[-1]
    return name.endswith(TEXT_SUFFIXES) or name in TEXT_NAMES


__all__ = [
    "MAX_FILES",
    "MAX_TREE",
    "GitHubRepoSource",
    "extract_snapshot",
]
