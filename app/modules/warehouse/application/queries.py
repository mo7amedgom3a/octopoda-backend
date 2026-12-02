"""``WarehousePort`` implementation: the read surface agents, MCP and ui_schema consume.

Reads go straight to the repository, scoped by ``org_id`` — the caller has already authorized its
own user, and the port must not require an ``ActorContext`` to answer "what is the graph?".
``propose`` is the one write, and it delegates to the service so the proposal goes through the very
same pipeline the HTTP route does.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app.core.errors import OctopodaError
from app.modules.warehouse.application.dto import ChangeScope
from app.modules.warehouse.application.serialization import decode_public_ids
from app.modules.warehouse.application.services import ChangeSetService
from app.modules.warehouse.application.validation import ChangeSetValidator
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.change_set.envelope import ChangeSetRequest
from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.entities import (
    Component,
    ComponentRevision,
    Connection,
)
from app.modules.warehouse.domain.graph import blast_radius
from app.modules.warehouse.domain.repositories import (
    ChangeSetRepository,
    GraphRepository,
    ProposalRepository,
)
from app.modules.warehouse.domain.value_objects import ChangeOrigin, ChangeSource, Lifecycle
from app.modules.warehouse.ports.inbound import (
    ComponentDTO,
    EdgeDTO,
    GraphDTO,
    ProposalDraft,
    ProposalPreviewDTO,
    ProposalRef,
    RevisionDocumentDTO,
    ValidationResultDTO,
)
from app.modules.warehouse.ports.outbound import ProjectsScope
from app.shared.authz import ActorContext

_OPS = TypeAdapter(list[ChangeOp])

#: Source component → origin for callers that arrive through the port.
_ORIGIN_BY_SOURCE: dict[str, ChangeOrigin] = {
    "dsl": ChangeOrigin.DSL,
    "canvas": ChangeOrigin.CANVAS,
    "agent": ChangeOrigin.AGENT,
    "mcp": ChangeOrigin.MCP,
    "cli": ChangeOrigin.CI,
    "terraform-import": ChangeOrigin.IMPORT,
    "restore": ChangeOrigin.RESTORE,
    "template": ChangeOrigin.TEMPLATE,
}


class WarehouseQueries:
    def __init__(  # noqa: PLR0917 - one repository per port
        self,
        graph: GraphRepository,
        validator: ChangeSetValidator,
        service: ChangeSetService,
        projects: ProjectsScope,
        proposals: ProposalRepository,
        change_sets: ChangeSetRepository,
    ) -> None:
        self._graph = graph
        self._validator = validator
        self._service = service
        self._projects = projects
        self._proposals = proposals
        self._change_sets = change_sets

    async def get_graph(self, org_id: UUID, architecture_id: UUID) -> GraphDTO | None:
        live = await self._graph.load_live_graph(org_id, architecture_id)
        head = await self._graph.head(org_id, architecture_id)
        return GraphDTO(
            architecture_id=architecture_id,
            revision=head.revision if head is not None else 0,
            components={
                subject_id: _component(component)
                for subject_id, component in live.components.items()
                if component.lifecycle != Lifecycle.DELETED
            },
            connections={
                subject_id: _edge(connection)
                for subject_id, connection in live.connections.items()
                if connection.lifecycle != Lifecycle.DELETED
            },
        )

    async def get_component(
        self, org_id: UUID, architecture_id: UUID, component_id: UUID
    ) -> ComponentDTO | None:
        component = await self._graph.get_component(org_id, architecture_id, component_id)
        return _component(component) if component is not None else None

    async def query_components(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        kind: str | None = None,
        handle_prefix: str | None = None,
        limit: int = 50,
    ) -> list[ComponentDTO]:
        live = await self._graph.load_live_graph(org_id, architecture_id)
        matches = [
            _component(component)
            for component in live.components.values()
            if component.lifecycle != Lifecycle.DELETED
            and (kind is None or component.resource_type_key == kind)
            and (handle_prefix is None or component.handle.startswith(handle_prefix))
        ]
        matches.sort(key=lambda item: item.handle)
        return matches[: max(1, min(limit, 500))]

    async def validate(
        self,
        org_id: UUID,
        architecture_id: UUID,
        ops: Sequence[dict[str, Any]],
    ) -> ValidationResultDTO:
        parsed = _parse_ops(ops)
        head = await self._graph.head(org_id, architecture_id)
        current = head.revision if head is not None else 0
        _plan, validation = await self._validator.run(
            org_id=org_id,
            architecture_id=architecture_id,
            ops=parsed,
            revision=current + 1,
        )
        return ValidationResultDTO(
            ok=validation.ok,
            current_revision=current,
            issues=tuple(issue.model_dump(by_alias=True, mode="json") for issue in validation.issues),
        )

    async def blast_radius(
        self, org_id: UUID, architecture_id: UUID, component_ids: Sequence[UUID]
    ) -> set[UUID]:
        live = await self._graph.load_live_graph(org_id, architecture_id)
        return blast_radius(live, component_ids)

    async def load_revisions(
        self, org_id: UUID, architecture_id: UUID, revision_ids: Sequence[UUID]
    ) -> list[RevisionDocumentDTO]:
        rows = await self._graph.load_revisions(org_id, architecture_id, revision_ids)
        return [
            RevisionDocumentDTO(
                revision_id=row.id,
                subject_id=row.subject_id,
                subject_type=("component" if isinstance(row, ComponentRevision) else "connection"),
                document=row.document,
            )
            for row in rows
        ]

    async def proposal_for_change_set(self, org_id: UUID, change_set_id: UUID) -> ProposalRef | None:
        proposal = await self._proposals.get_by_change_set(org_id, change_set_id)
        if proposal is None:
            return None
        return ProposalRef(
            proposal_id=proposal.id,
            change_set_id=proposal.change_set_id,
            status=proposal.status.value,
        )

    async def proposal_preview(self, org_id: UUID, proposal_id: UUID) -> ProposalPreviewDTO | None:
        proposal = await self._proposals.get(proposal_id)
        if proposal is None or proposal.org_id != org_id:
            return None
        change_set = await self._change_sets.get(proposal.change_set_id)
        if change_set is None or change_set.org_id != org_id:
            return None
        head = await self._graph.head(org_id, change_set.architecture_id)
        current = head.revision if head is not None else 0
        plan, _validation = await self._validator.run(
            org_id=org_id,
            architecture_id=change_set.architecture_id,
            ops=list(change_set.ops),
            revision=current + 1,
        )
        if plan is None:
            return None
        # `Plan` carries only the components/connections touched by the ops; merge the live graph
        # so the preview is the complete graph the proposal would produce.
        live = await self._graph.load_live_graph(org_id, change_set.architecture_id)
        components = dict(live.components)
        components.update(plan.components)
        for removed in plan.removed_component_ids:
            components.pop(removed, None)
        connections = dict(live.connections)
        connections.update(plan.connections)
        for removed in plan.removed_connection_ids:
            connections.pop(removed, None)
        graph = GraphDTO(
            architecture_id=change_set.architecture_id,
            revision=plan.revision,
            components={
                subject_id: _component(component)
                for subject_id, component in components.items()
                if component.lifecycle != Lifecycle.DELETED
            },
            connections={
                subject_id: _edge(connection)
                for subject_id, connection in connections.items()
                if connection.lifecycle != Lifecycle.DELETED
            },
        )
        return ProposalPreviewDTO(
            proposal_id=proposal.id,
            architecture_id=change_set.architecture_id,
            base_revision=change_set.base_revision,
            revision=plan.revision,
            graph=graph,
        )

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        draft: ProposalDraft,
    ) -> ProposalRef | None:
        project_id = await self._projects.project_for(org_id, architecture_id)
        if project_id is None:
            return None
        request = ChangeSetRequest(
            base_revision=draft.base_revision,
            source=ChangeSource(component=draft.source),
            ops=_parse_ops(draft.ops),
            origin=_ORIGIN_BY_SOURCE.get(draft.source, ChangeOrigin.AGENT),
        )
        view = await self._service.propose(
            actor,
            ChangeScope(
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
            ),
            request,
            title=draft.title,
            rationale=draft.rationale,
            idempotency_key=draft.idempotency_key,
        )
        return ProposalRef(
            proposal_id=view.proposal.id,
            change_set_id=view.change_set.id,
            status=view.proposal.status.value,
        )


def _parse_ops(ops: Sequence[dict[str, Any]]) -> list[ChangeOp]:
    try:
        return _OPS.validate_python([decode_public_ids(op) for op in ops])
    except ValidationError as exc:
        raise OctopodaError(
            "The change-set ops are not valid",
            code=codes.ERROR_SCHEMA,
            status_code=422,
            details={"errors": exc.errors(include_url=False)},
        ) from exc


def _component(component: Component) -> ComponentDTO:
    return ComponentDTO(
        id=component.id,
        handle=component.handle,
        name=component.name,
        kind=component.resource_type_key,
        canonical_kind=component.canonical_kind_id,
        category=component.category,
        parent_id=component.parent_id,
        owned_by_id=component.owned_by_id,
        overrides=component.overrides,
        injected=component.injected,
        tags=component.tags,
        ownership=component.ownership.model_dump(by_alias=True, mode="json")
        if component.ownership is not None
        else None,
        source_refs=[ref.model_dump(by_alias=True, mode="json") for ref in component.source_refs],
        extensions=component.extensions,
        lifecycle=component.lifecycle.value,
        revision=component.current_revision_id,
    )


def _edge(connection: Connection) -> EdgeDTO:
    return EdgeDTO(
        id=connection.id,
        from_id=connection.from_component_id,
        to_id=connection.to_component_id,
        intent=connection.intent.value,
        protocol=connection.protocol,
        port=connection.port,
        actions=tuple(connection.actions),
        config=connection.config,
        revision=connection.current_revision_id,
    )
