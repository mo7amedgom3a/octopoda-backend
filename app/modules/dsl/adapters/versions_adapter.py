"""``DslGraphReader.version`` over the versions module's snapshot port.

A snapshot carries the immutable revision documents (camelCase, the shape the warehouse writes
in ``content_document``/``connection_document``); this rebuilds the neutral graph from them.
"""

from typing import Any
from uuid import UUID

from app.modules.dsl.adapters.warehouse_adapter import WarehouseDslAdapter
from app.modules.dsl.domain.graph import GraphComponent, GraphEdge, GraphModel
from app.modules.versions.ports.inbound import VersionSnapshots

_DELETED = "deleted"


class VersionsDslAdapter:
    def __init__(self, versions: VersionSnapshots) -> None:
        self._versions = versions

    async def version(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> GraphModel | None:
        snapshot = await self._versions.snapshot(org_id, architecture_id, version_id)
        if snapshot is None:
            return None
        components = [
            _component(str(item.subject_id), item.document)
            for item in snapshot.components
            if item.document.get("lifecycle") != _DELETED
        ]
        edges = [
            _edge(str(item.subject_id), item.document)
            for item in snapshot.connections
            if item.document.get("lifecycle") != _DELETED
        ]
        return GraphModel(components, edges, revision=snapshot.graph_revision)


def _text(value: Any) -> str | None:
    return str(value) if value else None


def _component(subject_id: str, document: dict[str, Any]) -> GraphComponent:
    return GraphComponent(
        id=subject_id,
        handle=str(document.get("handle") or subject_id),
        kind=str(document.get("kind") or "generic"),
        parent_id=_text(document.get("parentId")),
        owned_by_id=_text(document.get("ownedById")),
        overrides=dict(document.get("overrides") or {}),
    )


def _edge(subject_id: str, document: dict[str, Any]) -> GraphEdge:
    port = document.get("port")
    return GraphEdge(
        id=subject_id,
        from_id=str(document.get("fromId")),
        to_id=str(document.get("toId")),
        intent=str(document.get("intent")),
        protocol=document.get("protocol"),
        port=int(port) if port is not None else None,
        actions=tuple(document.get("actions") or ()),
        config=dict(document.get("config") or {}),
    )


class DslGraphs:
    """Composes the head reader (warehouse) and the version reader (versions)."""

    def __init__(self, head: WarehouseDslAdapter, versions: VersionsDslAdapter) -> None:
        self._head = head
        self._versions = versions

    async def head(self, org_id: UUID, architecture_id: UUID) -> GraphModel | None:
        return await self._head.head(org_id, architecture_id)

    async def version(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> GraphModel | None:
        return await self._versions.version(org_id, architecture_id, version_id)


__all__ = ["DslGraphs", "VersionsDslAdapter"]
