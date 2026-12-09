"""The ``RepoSnapshotPort``: the bound repository's current commit, for other modules (agents)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.ports.inbound import BoundRepositorySnapshot
from app.modules.git_integration.ports.outbound import RepoSource
from app.shared.repo_inventory import detect_inventory

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class BoundRepositorySnapshots:
    def __init__(
        self,
        *,
        sources: Mapping[str, RepoSource],
        store: Callable[[AsyncSession], GitStore],
        sessions: SessionFactory = session_scope,
    ) -> None:
        self._sources = sources
        self._store = store
        self._sessions = sessions

    async def snapshot(self, org_id: UUID, architecture_id: UUID) -> BoundRepositorySnapshot | None:
        async with self._sessions() as session:
            binding = await self._store(session).binding_for_architecture(org_id, architecture_id)
        if binding is None or binding.disconnected_at is not None:
            return None
        source = self._sources.get(binding.provider.value)
        if source is None:
            return None
        snapshot = await source.fetch(
            binding.full_name,
            ref="",
            branch=binding.default_branch,
            root_path=binding.root_path,
            installation=binding.installation_ref,
        )
        tree = snapshot.tree or tuple(snapshot.files)
        return BoundRepositorySnapshot(
            full_name=snapshot.full_name,
            branch=snapshot.branch,
            commit_sha=snapshot.commit_sha,
            root_path=snapshot.root_path,
            provider=binding.provider.value,
            tree=tuple(tree),
            files=dict(snapshot.files),
            inventory=detect_inventory(tree, snapshot.files).to_dict(),
        )


__all__ = ["BoundRepositorySnapshots"]
