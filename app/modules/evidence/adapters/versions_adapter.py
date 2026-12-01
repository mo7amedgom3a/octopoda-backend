"""``VersionGraphSource`` over the versions module's snapshot port.

A version is immutable, so evidence can price and map it without ever reading the live graph. The
documents are the same content-addressed revisions the exporter renders.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from app.modules.evidence.ports.outbound import (
    VersionComponent,
    VersionConnection,
    VersionGraph,
    VersionHead,
    VersionRef,
)
from app.modules.versions.ports.inbound import (
    VersionHeads,
    VersionLookup,
    VersionSnapshotDTO,
    VersionSnapshots,
)


def _uuid(value: Any) -> UUID | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _source_addresses(body: dict[str, Any]) -> tuple[str, ...]:
    addresses: list[str] = []
    for ref in body.get("sourceRefs") or ():
        if isinstance(ref, dict):
            address = ref.get("address")
            if isinstance(address, str) and address:
                addresses.append(address)
    return tuple(addresses)


def _component(document: Any) -> VersionComponent | None:
    body = document.document
    kind = body.get("kind")
    handle = body.get("handle")
    if not isinstance(kind, str) or not isinstance(handle, str):
        return None
    name = body.get("name")
    return VersionComponent(
        id=document.subject_id,
        handle=handle,
        name=name if isinstance(name, str) and name else handle,
        kind=kind,
        parent_id=_uuid(body.get("parentId")),
        owner_id=_uuid(body.get("ownedById")),
        overrides=dict(body.get("overrides") or {}),
        source_addresses=_source_addresses(body),
    )


def _connection(document: Any) -> VersionConnection | None:
    body = document.document
    from_id = _uuid(body.get("fromId"))
    to_id = _uuid(body.get("toId"))
    intent = body.get("intent")
    if from_id is None or to_id is None or not isinstance(intent, str):
        return None
    return VersionConnection(
        id=document.subject_id,
        from_id=from_id,
        to_id=to_id,
        intent=intent,
        config=dict(body.get("config") or {}),
    )


class VersionsGraphAdapter:
    def __init__(self, snapshots: VersionSnapshots) -> None:
        self._snapshots = snapshots

    async def snapshot(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> VersionGraph | None:
        snapshot: VersionSnapshotDTO | None = await self._snapshots.snapshot(
            org_id, architecture_id, version_id
        )
        if snapshot is None:
            return None
        components = tuple(
            component for document in snapshot.components if (component := _component(document)) is not None
        )
        connections = tuple(
            connection
            for document in snapshot.connections
            if (connection := _connection(document)) is not None
        )
        return VersionGraph(
            version_id=snapshot.version.id,
            architecture_id=snapshot.version.architecture_id,
            graph_revision=snapshot.graph_revision,
            graph_hash=snapshot.graph_hash,
            components=components,
            connections=connections,
        )


class VersionsRefAdapter:
    """``VersionResolver`` over the versions module's lookup."""

    def __init__(self, lookup: VersionLookup) -> None:
        self._lookup = lookup

    async def resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionRef | None:
        version = await self._lookup.resolve(org_id, architecture_id, ref)
        if version is None:
            return None
        return VersionRef(id=version.id, seq=version.seq, label=version.label)


class VersionsHeadAdapter:
    """``VersionHeadSource`` over the versions module's cross-tenant heads read."""

    def __init__(self, heads: VersionHeads) -> None:
        self._heads = heads

    async def quiet_heads(
        self, *, created_after: datetime, created_before: datetime, limit: int
    ) -> list[VersionHead]:
        found = await self._heads.quiet_heads(
            created_after=created_after, created_before=created_before, limit=limit
        )
        return [
            VersionHead(
                org_id=head.org_id,
                project_id=head.project_id,
                architecture_id=head.architecture_id,
                version_id=head.version_id,
                seq=head.seq,
                created_at=head.created_at,
                component_ids=head.component_ids,
                connection_ids=head.connection_ids,
            )
            for head in found
        ]


__all__ = ["VersionsGraphAdapter", "VersionsHeadAdapter", "VersionsRefAdapter"]
