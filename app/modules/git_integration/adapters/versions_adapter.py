"""Version lookup and immutable version contents through the versions module's inbound ports."""

from typing import Any
from uuid import UUID

from app.modules.git_integration.ports.outbound import (
    GraphNode,
    HeadVersion,
    VersionContents,
    VersionEdge,
    VersionInfo,
)
from app.modules.versions.ports.inbound import VersionCommits, VersionLookup, VersionSnapshots


class VersionsRangeReader:
    def __init__(self, lookup: VersionLookup, snapshots: VersionSnapshots) -> None:
        self._lookup = lookup
        self._snapshots = snapshots

    async def resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionInfo | None:
        version = await self._lookup.resolve(org_id, architecture_id, ref)
        if version is None:
            return None
        return VersionInfo(id=version.id, seq=version.seq, label=version.label)

    async def contents(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> VersionContents:
        snapshot = await self._snapshots.snapshot(org_id, architecture_id, version_id)
        if snapshot is None:
            return VersionContents(nodes=[], edges=[])
        nodes: list[GraphNode] = []
        handles: dict[str, str] = {}
        for document in snapshot.components:
            body: dict[str, Any] = document.document
            handle, kind = body.get("handle"), body.get("kind")
            if not isinstance(handle, str) or not isinstance(kind, str):
                continue
            handles[str(document.subject_id)] = handle
            nodes.append(
                GraphNode(
                    id=str(document.subject_id),
                    handle=handle,
                    kind=kind,
                    overrides=dict(body.get("overrides") or {}),
                )
            )
        edges = [
            VersionEdge(
                source=handles.get(str(body.get("fromId")), "?"),
                target=handles.get(str(body.get("toId")), "?"),
                intent=str(body.get("intent") or ""),
            )
            for body in (document.document for document in snapshot.connections)
        ]
        return VersionContents(nodes=nodes, edges=edges)


class VersionsCommitLinker:
    """``VersionLinker`` over versions' ``VersionCommits`` (head version, ``source_commit``)."""

    def __init__(self, commits: VersionCommits) -> None:
        self._commits = commits

    async def latest(self, org_id: UUID, architecture_id: UUID) -> HeadVersion | None:
        version = await self._commits.latest(org_id, architecture_id)
        if version is None:
            return None
        return HeadVersion(
            id=version.id, seq=version.seq, created_at=version.created_at, source_commit=version.source_commit
        )

    async def link_commit(self, org_id: UUID, architecture_id: UUID, version_id: UUID, sha: str) -> bool:
        return await self._commits.link_commit(org_id, architecture_id, version_id, sha)

    async def revision_of(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None:
        return await self._commits.revision_of(org_id, architecture_id, version_id)


__all__ = ["VersionsCommitLinker", "VersionsRangeReader"]
