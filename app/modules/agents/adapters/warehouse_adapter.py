"""``GraphBackend`` over the warehouse's inbound port (read, dry-run, propose — never apply)."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.core.errors import OctopodaError
from app.modules.agents.ports.outbound import JsonDict
from app.modules.warehouse.ports.inbound import GraphDTO, ProposalDraft, WarehousePort
from app.shared.authz import ActorContext


class WarehouseGraphBackend:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def graph(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        if graph is None:
            return None
        found = _graph(graph)
        # What other runs prepared and nobody decided yet: an agent must not redo (or contradict)
        # a pending proposal without saying so.
        found["openProposals"] = [
            {**item, "id": str(item["id"])}
            for item in await self._warehouse.open_proposals(org_id, architecture_id, limit=5)
        ]
        return found

    async def proposal_graph(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID) -> JsonDict | None:
        preview = await self._warehouse.proposal_preview(org_id, proposal_id)
        if preview is None or preview.architecture_id != architecture_id:
            return None
        return {
            **_graph(preview.graph),
            "proposalId": str(proposal_id),
            "baseRevision": preview.base_revision,
        }

    async def validate(self, org_id: UUID, architecture_id: UUID, ops: Sequence[JsonDict]) -> JsonDict:
        try:
            result = await self._warehouse.validate(org_id, architecture_id, list(ops))
        except OctopodaError as exc:
            return _error(exc)
        return {"ok": result.ok, "currentRevision": result.current_revision, "issues": list(result.issues)}

    async def blast_radius(
        self, org_id: UUID, architecture_id: UUID, component_ids: Sequence[str]
    ) -> list[str]:
        ids = []
        for value in component_ids:
            try:
                ids.append(UUID(value))
            except ValueError:
                continue
        return sorted(str(item) for item in await self._warehouse.blast_radius(org_id, architecture_id, ids))

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str,
        ops: Sequence[JsonDict],
        source: str = "agent",
        idempotency_key: str | None = None,
    ) -> JsonDict:
        try:
            reference = await self._warehouse.propose(
                actor,
                org_id,
                architecture_id,
                ProposalDraft(
                    base_revision=base_revision,
                    title=title,
                    ops=list(ops),
                    source=source if source in {"agent", "mcp"} else "agent",
                    rationale=rationale or None,
                    idempotency_key=idempotency_key,
                ),
            )
        except OctopodaError as exc:
            return _error(exc)
        if reference is None:
            return {"error": {"code": "OCTO_AGENT_404_ARCHITECTURE", "message": "Architecture not found"}}
        return {
            "proposalId": str(reference.proposal_id),
            "changeSetId": str(reference.change_set_id),
            "status": reference.status,
        }


def _terraform_type(kind: str, extensions: dict[str, Any] | None) -> JsonDict:
    if kind != "generic":
        return {}
    terraform = (extensions or {}).get("terraform")
    if isinstance(terraform, dict) and isinstance(terraform.get("type"), str):
        return {"terraformType": terraform["type"]}
    return {}


def _graph(graph: GraphDTO) -> JsonDict:
    live = [component for component in graph.components.values() if component.lifecycle != "deleted"]
    return {
        "revision": graph.revision,
        "components": [
            {
                "id": str(component.id),
                "handle": component.handle,
                "name": component.name,
                "kind": component.kind,
                "parentId": str(component.parent_id) if component.parent_id else None,
                "ownedById": str(component.owned_by_id) if component.owned_by_id else None,
                "overrides": dict(component.overrides or {}),
                **_terraform_type(component.kind, component.extensions),
            }
            for component in sorted(live, key=lambda item: item.handle)
        ],
        "connections": [
            {
                "id": str(edge.id),
                "fromId": str(edge.from_id),
                "toId": str(edge.to_id),
                "intent": edge.intent,
                "actions": list(edge.actions),
            }
            for edge in graph.connections.values()
        ],
    }


def _error(exc: OctopodaError) -> JsonDict:
    details: Any = getattr(exc, "details", None)
    return {"error": {"code": exc.code, "message": str(exc), "details": details}}


__all__ = ["WarehouseGraphBackend"]
