"""Layout use cases: read the shared or the caller's layout, and save it last-write-wins.

A layout write bumps ``layout.layouts.revision`` and writes ``layout.changed``; it never touches the
graph revision and never creates a version (I6). The per-user row (``user_id`` set) falls back to the
shared row (``user_id`` null) on read, which is what the canvas wants before a user has moved
anything.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.core.ids import IdPrefix, encode
from app.modules.layout.application import policy
from app.modules.layout.application.dto import LayoutScope, LayoutView
from app.modules.layout.domain.entities import LayoutDocument
from app.modules.layout.domain.repositories import LayoutRepository
from app.modules.layout.domain.value_objects import EdgeLayout, Lens, NodeLayout, Point, Size, Viewport
from app.modules.layout.ports.inbound import LayoutDTO, NodePlacement
from app.shared.authz import ActorContext
from app.shared.clock import utcnow

#: Size of a node placed on the canvas before the client reports one (the catalog default view).
DEFAULT_NODE_WIDTH = 220.0
DEFAULT_NODE_HEIGHT = 76.0

LAYOUT_CHANGED = "layout.changed"
AGGREGATE_ARCHITECTURE = "architecture"


class LayoutService:
    def __init__(self, session: AsyncSession, layouts: LayoutRepository) -> None:
        self._session = session
        self._layouts = layouts

    async def read_layout(
        self,
        actor: ActorContext,
        scope: LayoutScope,
        *,
        view_id: str,
        mine: bool,
    ) -> LayoutView:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        if mine:
            own = await self._layouts.get(
                scope.org_id, scope.architecture_id, view_id, policy.user_id_of(actor)
            )
            if own is not None:
                return LayoutView(document=own, shared=False)
        shared = await self._layouts.get(scope.org_id, scope.architecture_id, view_id, None)
        if shared is not None:
            return LayoutView(document=shared, shared=True)
        return LayoutView(document=_empty(scope, view_id), shared=True)

    async def save_layout(
        self,
        actor: ActorContext,
        scope: LayoutScope,
        *,
        view_id: str,
        mine: bool,
        lens: Lens | None = None,
        viewport: Viewport | None = None,
        nodes: dict[str, NodeLayout] | None = None,
        edges: dict[str, EdgeLayout] | None = None,
        hidden: list[str] | None = None,
    ) -> LayoutView:
        policy.require_write(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        user_id = policy.user_id_of(actor) if mine else None
        existing = await self._layouts.get(scope.org_id, scope.architecture_id, view_id, user_id)
        now = utcnow()
        document = existing or _empty(scope, view_id, user_id=user_id)
        if lens is not None:
            document.lens = lens
        if viewport is not None:
            document.viewport = viewport
        if nodes is not None:
            document.nodes = nodes
        if edges is not None:
            document.edges = edges
        if hidden is not None:
            document.hidden = hidden
        document.revision = (existing.revision if existing is not None else 0) + 1
        document.user_id = user_id
        document.updated_by = policy.user_id_of(actor)
        document.updated_at = now
        await self._layouts.upsert(document)
        await outbox.write(
            self._session,
            OutboxEvent(
                org_id=scope.org_id,
                event_type=LAYOUT_CHANGED,
                aggregate_type=AGGREGATE_ARCHITECTURE,
                aggregate_id=scope.architecture_id,
                architecture_id=scope.architecture_id,
                payload={
                    "architectureId": encode(IdPrefix.ARCHITECTURE, scope.architecture_id),
                    "viewId": document.view_id,
                    "revision": document.revision,
                    "userId": str(user_id) if user_id is not None else None,
                },
            ),
        )
        return LayoutView(document=document, shared=user_id is None)

    # --- the inbound port (ui_schema) -------------------------------------------------------

    async def merge_nodes(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        view_id: str,
        placements: dict[str, NodePlacement],
    ) -> int:
        scope = LayoutScope(org_id=org_id, project_id=project_id, architecture_id=architecture_id)
        existing = await self._layouts.get(org_id, architecture_id, view_id, None)
        nodes: dict[str, NodeLayout] = dict(existing.nodes) if existing is not None else {}
        for node_id, placement in placements.items():
            current = nodes.get(node_id)
            width = placement.width or (current.size.width if current else DEFAULT_NODE_WIDTH)
            height = placement.height or (current.size.height if current else DEFAULT_NODE_HEIGHT)
            updated = {
                "position": Point(x=placement.x, y=placement.y),
                "size": Size(width=width, height=height),
                "pinned": placement.pinned,
            }
            nodes[node_id] = current.model_copy(update=updated) if current else NodeLayout(**updated)
        view = await self.save_layout(actor, scope, view_id=view_id, mine=False, nodes=nodes)
        return view.document.revision

    async def get_layout(
        self, org_id: UUID, architecture_id: UUID, view_id: str = "default"
    ) -> LayoutDTO | None:
        found = await self._layouts.get(org_id, architecture_id, view_id, None)
        if found is None:
            return None
        return LayoutDTO(
            architecture_id=found.architecture_id,
            view_id=found.view_id,
            revision=found.revision,
            lens=found.lens.value,
            viewport=found.viewport.model_dump(by_alias=True, mode="json"),
            nodes={key: node.model_dump(by_alias=True, mode="json") for key, node in found.nodes.items()},
            edges={key: edge.model_dump(by_alias=True, mode="json") for key, edge in found.edges.items()},
            hidden=list(found.hidden),
        )


def _empty(scope: LayoutScope, view_id: str, *, user_id: UUID | None = None) -> LayoutDocument:
    now = utcnow()
    return LayoutDocument(
        org_id=scope.org_id,
        architecture_id=scope.architecture_id,
        view_id=view_id,
        user_id=user_id,
        lens=Lens.ARCHITECT,
        revision=0,
        viewport=Viewport(),
        nodes={},
        edges={},
        hidden=[],
        created_at=now,
        updated_at=now,
    )
