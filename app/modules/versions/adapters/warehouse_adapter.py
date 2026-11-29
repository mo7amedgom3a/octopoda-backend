"""`WarehouseReader` over the warehouse's inbound port.

Versions stores pointers; this adapter is the only place that knows how to turn a pointer back into
a document, and the only place that calls the warehouse to propose a restore.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.modules.versions.ports.outbound import (
    CurrentGraph,
    GraphEdge,
    GraphNode,
    ProposalRef,
    RevisionDoc,
)
from app.modules.warehouse.ports.inbound import ComponentDTO, EdgeDTO, ProposalDraft, WarehousePort
from app.shared.authz import ActorContext


class WarehouseReaderAdapter:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def current_graph(self, org_id: UUID, architecture_id: UUID) -> CurrentGraph | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        if graph is None:
            return None
        return CurrentGraph(
            architecture_id=graph.architecture_id,
            revision=graph.revision,
            components={
                subject_id: GraphNode(
                    id=subject_id,
                    revision_id=component.revision,
                    document=_component_document(component),
                )
                for subject_id, component in graph.components.items()
            },
            connections={
                subject_id: GraphEdge(
                    id=subject_id,
                    revision_id=edge.revision,
                    document=_edge_document(edge),
                )
                for subject_id, edge in graph.connections.items()
            },
        )

    async def revisions(
        self, org_id: UUID, architecture_id: UUID, revision_ids: Sequence[UUID]
    ) -> list[RevisionDoc]:
        documents = await self._warehouse.load_revisions(org_id, architecture_id, revision_ids)
        return [
            RevisionDoc(
                revision_id=document.revision_id,
                subject_id=document.subject_id,
                subject_type=document.subject_type,
                document=document.document,
            )
            for document in documents
        ]

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str | None,
        ops: list[dict[str, Any]],
    ) -> ProposalRef | None:
        reference = await self._warehouse.propose(
            actor,
            org_id,
            architecture_id,
            ProposalDraft(
                base_revision=base_revision,
                title=title,
                ops=ops,
                source="restore",
                rationale=rationale,
            ),
        )
        if reference is None:
            return None
        return ProposalRef(
            proposal_id=reference.proposal_id,
            change_set_id=reference.change_set_id,
            status=reference.status,
        )


def _component_document(component: ComponentDTO) -> dict[str, Any]:
    """The same semantic shape the warehouse hashes, so a diff compares like with like."""
    return {
        "handle": component.handle,
        "name": component.name,
        "kind": component.kind,
        "canonicalKind": component.canonical_kind,
        "parentId": str(component.parent_id) if component.parent_id is not None else None,
        "ownedById": str(component.owned_by_id) if component.owned_by_id is not None else None,
        "overrides": component.overrides,
        "tags": component.tags,
        "ownership": component.ownership,
        "sourceRefs": component.source_refs,
        "extensions": component.extensions,
        "lifecycle": component.lifecycle,
    }


def _edge_document(edge: EdgeDTO) -> dict[str, Any]:
    return {
        "fromId": str(edge.from_id),
        "toId": str(edge.to_id),
        "intent": edge.intent,
        "protocol": edge.protocol,
        "port": edge.port,
        "actions": list(edge.actions),
        "config": edge.config,
    }
