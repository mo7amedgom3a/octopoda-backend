"""``WarehouseProposals`` over the warehouse's inbound port.

The importer may only *propose*: ``propose`` is the single write, and the warehouse derives
``origin=import`` and authority ``terraform`` from ``source="terraform-import"``.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.modules.terraform.ports.outbound import ProposalRefDTO, RevisionDocument, VersionSnapshot
from app.modules.warehouse.ports.inbound import GraphDTO, ProposalDraft, ProposalRef, WarehousePort
from app.shared.authz import ActorContext

TERRAFORM_SOURCE = "terraform-import"


class WarehouseAdapter:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def head_revision(self, org_id: UUID, architecture_id: UUID) -> int | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        return graph.revision if graph is not None else None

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
    ) -> ProposalRefDTO | None:
        reference = await self._warehouse.propose(
            actor,
            org_id,
            architecture_id,
            ProposalDraft(
                base_revision=base_revision,
                title=title,
                ops=ops,
                source=TERRAFORM_SOURCE,
                rationale=rationale,
            ),
        )
        return _reference(reference)

    async def proposal_for_change_set(self, org_id: UUID, change_set_id: UUID) -> ProposalRefDTO | None:
        return _reference(await self._warehouse.proposal_for_change_set(org_id, change_set_id))

    async def head_snapshot(self, org_id: UUID, architecture_id: UUID) -> VersionSnapshot | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        return _snapshot(graph, architecture_id) if graph is not None else None


def _reference(reference: ProposalRef | None) -> ProposalRefDTO | None:
    if reference is None:
        return None
    return ProposalRefDTO(
        proposal_id=reference.proposal_id,
        change_set_id=reference.change_set_id,
        status=reference.status,
    )


class WarehouseDraftGraphs:
    """``DraftGraphs`` over the warehouse port: the live head or a proposal preview as a snapshot."""

    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def head(self, org_id: UUID, architecture_id: UUID) -> VersionSnapshot | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        return _snapshot(graph, architecture_id) if graph is not None else None

    async def proposal(self, org_id: UUID, proposal_id: UUID) -> VersionSnapshot | None:
        preview = await self._warehouse.proposal_preview(org_id, proposal_id)
        return _snapshot(preview.graph, proposal_id) if preview is not None else None

    async def ops(
        self, org_id: UUID, architecture_id: UUID, ops: Sequence[dict[str, Any]]
    ) -> VersionSnapshot | None:
        graph = await self._warehouse.preview_ops(org_id, architecture_id, ops)
        return _snapshot(graph, architecture_id) if graph is not None else None


def _snapshot(graph: GraphDTO, version_id: UUID) -> VersionSnapshot:
    live = [item for item in graph.components.values() if item.lifecycle != "deleted"]
    return VersionSnapshot(
        version_id=version_id,
        architecture_id=graph.architecture_id,
        seq=0,
        label="draft",
        graph_revision=graph.revision,
        graph_hash="",
        status="draft",
        parent_version_id=None,
        components=[
            RevisionDocument(
                revision_id=item.revision or item.id,
                subject_id=item.id,
                subject_type="component",
                document={
                    "handle": item.handle,
                    "kind": item.kind,
                    "overrides": dict(item.overrides),
                    "tags": dict(item.tags),
                    "parentId": str(item.parent_id) if item.parent_id else None,
                    "ownedById": str(item.owned_by_id) if item.owned_by_id else None,
                    "extensions": dict(item.extensions),
                    "sourceRefs": [dict(ref) for ref in item.source_refs],
                    "injected": dict(item.injected),
                },
            )
            for item in live
        ],
        connections=[
            RevisionDocument(
                revision_id=edge.revision or edge.id,
                subject_id=edge.id,
                subject_type="connection",
                document={
                    "fromId": str(edge.from_id),
                    "toId": str(edge.to_id),
                    "intent": edge.intent,
                    "actions": list(edge.actions),
                    "protocol": edge.protocol,
                    "port": edge.port,
                    "config": dict(edge.config),
                },
            )
            for edge in graph.connections.values()
        ],
    )


__all__ = ["TERRAFORM_SOURCE", "WarehouseAdapter", "WarehouseDraftGraphs"]
