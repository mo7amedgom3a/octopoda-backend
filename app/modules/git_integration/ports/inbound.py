"""Public contract of this module: facade Protocol + DTOs other modules may import."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID


@dataclass(frozen=True)
class BoundRepositorySnapshot:
    """One commit of the repository bound to an architecture, read through its installation.

    ``files`` are repo-relative text files (bounded by the source); ``inventory`` is the
    ``app.shared.repo_inventory`` dictionary. Repository content is untrusted data.
    """

    full_name: str
    branch: str
    commit_sha: str
    root_path: str
    provider: str
    tree: tuple[str, ...] = ()
    files: dict[str, str] = field(default_factory=dict)
    inventory: dict[str, Any] = field(default_factory=dict)


class RepoSnapshotPort(Protocol):
    """Read the architecture's bound repository (private repositories included)."""

    async def snapshot(self, org_id: UUID, architecture_id: UUID) -> BoundRepositorySnapshot | None:
        """``None`` when no repository is bound (or it was disconnected)."""
        ...


__all__ = ["BoundRepositorySnapshot", "RepoSnapshotPort"]
