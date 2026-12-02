"""UI actions and the component record (the inspector).

``dispatch``: translate canvas actions → warehouse ops (one change set, origin ``canvas``) and merge
positions into the shared layout. ``dryRun`` validates without writing. Semantic changes obey every
change-set rule (role/scope, baseRevision 409, Idempotency-Key replay, stored rejections); layout
moves never bump the graph revision. Warehouse issues are mapped back to the action that caused them.

``component_record``: one component with its effective config, form, per-field provenance,
connections, children/companions, finding/cost badges and what the caller may do next.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, encode
from app.modules.ui_schema.application import policy
from app.modules.ui_schema.application.controllers import Action, AddAction, ConnectAction, temp_id, translate
from app.modules.ui_schema.application.form_schema import build_form_schema
from app.modules.ui_schema.application.policy import ViewScope
from app.modules.ui_schema.application.view_models import effective_resource
from app.modules.ui_schema.ports.outbound import (
    BadgeReader,
    ChangeSubmitter,
    GraphReader,
    GraphSnapshot,
    KindCatalog,
    KindView,
    LayoutWriter,
    Placement,
)
from app.shared.authz import ActorContext, Role, Scope, role_at_least

_OP_PATH = re.compile(r"^/ops/(\d+)")
ERROR_IDEMPOTENCY_REQUIRED = "OCTO_UI_422_IDEMPOTENCY_REQUIRED"
ERROR_ACTIONS = "OCTO_UI_400_ACTIONS"
ERROR_IDEMPOTENCY_MISMATCH = "OCTO_UI_409_IDEMPOTENCY_MISMATCH"


@dataclass(frozen=True, slots=True)
class ActionRequest:
    base_revision: int
    actions: list[Action]
    dry_run: bool = False
    view_id: str = "default"
    idempotency_key: str | None = None


@dataclass(frozen=True, slots=True)
class ActionResult:
    applied: bool
    dry_run: bool
    http_status: int
    base_revision: int
    revision: int | None
    ops: list[dict[str, Any]] = field(default_factory=list)
    op_actions: list[int] = field(default_factory=list)
    id_map: dict[str, UUID] = field(default_factory=dict)  # client ref → id
    edge_refs: frozenset[str] = frozenset()  # refs that name connections (the rest are components)
    issues: list[dict[str, Any]] = field(default_factory=list)
    change_set_id: UUID | None = None
    layout_revision: int | None = None
    placed: list[UUID | str] = field(default_factory=list)
    error_code: str | None = None
    message: str | None = None


class ActionService:
    def __init__(
        self,
        graph: GraphReader,
        kinds: KindCatalog,
        submitter: ChangeSubmitter,
        layouts: LayoutWriter,
        badges: BadgeReader,
    ) -> None:
        self._graph = graph
        self._kinds = kinds
        self._submitter = submitter
        self._layouts = layouts
        self._badges = badges

    # -- actions ----------------------------------------------------------------------------------

    async def dispatch(
        self, actor: ActorContext, scope: ViewScope, request: ActionRequest, *, archived: bool = False
    ) -> ActionResult:
        policy.require_write(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        source_ref = f"canvas#{request_hash(request)}"
        if request.idempotency_key and not request.dry_run:
            replayed = await self._replay(actor, scope, request, source_ref)
            if replayed is not None:
                return replayed
        graph = await self._snapshot(scope)
        kinds = await self._kinds_for(graph, request.actions)
        plan = translate(request.actions, graph, kinds)
        if plan.issues:
            return ActionResult(
                applied=False,
                dry_run=request.dry_run,
                http_status=400,
                base_revision=request.base_revision,
                revision=graph.revision,
                ops=plan.ops,
                op_actions=plan.op_actions,
                issues=plan.issues,
                error_code=ERROR_ACTIONS,
                message=plan.issues[0]["message"],
            )

        ids = dict(
            zip(
                ("org_id", "project_id", "architecture_id"),
                (scope.org_id, scope.project_id, scope.architecture_id),
                strict=True,
            )
        )
        if not plan.ops:  # layout only: LWW, no graph revision, no idempotency needed
            layout_revision: int | None = None
            placed: list[UUID | str] = []
            if plan.placements and not request.dry_run:
                layout_revision, placed = await self._place(
                    actor, scope, request.view_id, plan.placements, {}
                )
            return ActionResult(
                applied=bool(placed),
                dry_run=request.dry_run,
                http_status=200,
                base_revision=request.base_revision,
                revision=graph.revision,
                layout_revision=layout_revision,
                placed=placed,
            )

        if request.dry_run:
            outcome = await self._submitter.dry_run(
                actor, **ids, archived=archived, base_revision=request.base_revision, ops=plan.ops
            )
        else:
            if not request.idempotency_key:
                raise OctopodaError(
                    "An Idempotency-Key header is required to apply canvas actions",
                    code=ERROR_IDEMPOTENCY_REQUIRED,
                    status_code=422,
                )
            outcome = await self._submitter.submit(
                actor,
                **ids,
                archived=archived,
                base_revision=request.base_revision,
                ops=plan.ops,
                idempotency_key=request.idempotency_key,
                source_ref=source_ref,
            )
        issues = [_with_action(issue, plan.op_actions) for issue in outcome.issues]
        id_map = {ref: outcome.temp_ids[temp] for ref, temp in plan.refs.items() if temp in outcome.temp_ids}
        layout_revision = None
        placed = []
        if outcome.applied and plan.placements:
            layout_revision, placed = await self._place(
                actor, scope, request.view_id, plan.placements, outcome.temp_ids
            )
        return ActionResult(
            applied=outcome.applied,
            dry_run=request.dry_run,
            http_status=outcome.http_status,
            base_revision=request.base_revision,
            revision=outcome.revision if outcome.applied else outcome.current_revision,
            ops=plan.ops,
            op_actions=plan.op_actions,
            id_map=id_map,
            edge_refs=frozenset(a.ref for a in request.actions if isinstance(a, ConnectAction) and a.ref),
            issues=issues,
            change_set_id=outcome.change_set_id,
            layout_revision=layout_revision,
            placed=placed,
            error_code=outcome.error_code,
            message=outcome.message,
        )

    async def _replay(
        self, actor: ActorContext, scope: ViewScope, request: ActionRequest, source_ref: str
    ) -> ActionResult | None:
        """A retried request is answered from the stored change set: re-translating against today's
        graph could generate different handles. A different body under the same key is a 409."""
        assert request.idempotency_key is not None  # noqa: S101 - checked by the caller
        stored = await self._submitter.replay(
            actor,
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            idempotency_key=request.idempotency_key,
        )
        if stored is None:
            return None
        if stored.source_ref != source_ref:
            raise ConflictError(
                "This Idempotency-Key was already used with different actions",
                code=ERROR_IDEMPOTENCY_MISMATCH,
            )
        refs = _refs(request.actions)
        return ActionResult(
            applied=stored.applied,
            dry_run=False,
            http_status=stored.http_status,
            base_revision=request.base_revision,
            revision=stored.revision if stored.applied else stored.current_revision,
            id_map={ref: stored.temp_ids[temp] for ref, temp in refs.items() if temp in stored.temp_ids},
            edge_refs=frozenset(a.ref for a in request.actions if isinstance(a, ConnectAction) and a.ref),
            issues=[dict(issue) for issue in stored.issues],
            change_set_id=stored.change_set_id,
            error_code=stored.error_code,
            message=stored.message,
        )

    async def _place(
        self,
        actor: ActorContext,
        scope: ViewScope,
        view_id: str,
        placements: list[tuple[str, Placement, int]],
        temp_ids: dict[str, UUID],
    ) -> tuple[int, list[UUID | str]]:
        # The shared layout is keyed by public component ids (`cmp_…`): that is what the view's
        # auto-layout reads (auto_layout._stored) and what `PUT …/layout` writes.
        resolved: dict[str, Placement] = {}
        placed: list[UUID] = []
        for reference, placement, _index in placements:
            node = temp_ids.get(reference, reference)
            node_id = node if isinstance(node, UUID) else UUID(str(node))
            resolved[encode(IdPrefix.COMPONENT, node_id)] = placement
            if node_id not in placed:
                placed.append(node_id)
        revision = await self._layouts.place(
            actor,
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            view_id=view_id,
            placements=resolved,
        )
        return revision, list(placed)

    # -- component record -------------------------------------------------------------------------

    async def component_record(
        self, actor: ActorContext, scope: ViewScope, component_id: UUID
    ) -> dict[str, Any]:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        graph = await self._snapshot(scope)
        node = graph.nodes.get(component_id)
        if node is None or node.lifecycle == "deleted":
            raise NotFoundError("Component not found", code=policy.ERROR_NOT_FOUND)
        kind = await self._kinds.get(node.kind)
        provenance = await self._submitter.provenance(
            actor,
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            component_id=component_id,
        )
        badges = await self._badges.badges(scope.org_id, scope.architecture_id, component_id)
        parent = graph.nodes.get(node.parent_id) if node.parent_id else None
        children = [
            n for n in graph.nodes.values() if n.parent_id == component_id and n.lifecycle != "deleted"
        ]
        companions = [
            n for n in graph.nodes.values() if n.owned_by_id == component_id and n.lifecycle != "deleted"
        ]
        owner = graph.nodes.get(node.owned_by_id) if node.owned_by_id else None
        all_kinds = await self._kinds.all()
        can_edit = _can_edit(actor)

        def brief(item: Any) -> dict[str, Any]:
            return {"id": item.id, "handle": item.handle, "kind": item.kind}

        return {
            "revision": graph.revision,
            "component": {
                "id": node.id,
                "handle": node.handle,
                "name": node.name,
                "kind": node.kind,
                "displayName": kind.display_name if kind else node.kind,
                "iconUrl": kind.icon_url if kind else None,
                "shape": kind.shape if kind else None,
                "lifecycle": node.lifecycle,
                "parent": brief(parent) if parent else None,
                "owner": brief(owner) if owner else None,
            },
            "children": [brief(item) for item in sorted(children, key=lambda n: n.handle)],
            "companions": [brief(item) for item in sorted(companions, key=lambda n: n.handle)],
            "config": {
                "effective": effective_resource(node, kind),
                "overrides": node.overrides,
                "defaults": kind.defaults if kind else {},
                "injected": node.injected,
            },
            "form": build_form_schema(kind) if kind else None,
            "provenance": [
                {
                    "path": entry.path,
                    "authority": entry.authority,
                    "source": entry.source,
                    "ref": entry.ref,
                    "changeSetId": entry.change_set_id,
                    "revision": entry.revision,
                    "actor": entry.actor,
                    "recordedAt": entry.recorded_at,
                }
                for entry in provenance
            ],
            "connections": {
                "outbound": [
                    _edge(edge, graph, edge.to_id)
                    for edge in graph.edges.values()
                    if edge.from_id == component_id
                ],
                "inbound": [
                    _edge(edge, graph, edge.from_id)
                    for edge in graph.edges.values()
                    if edge.to_id == component_id
                ],
            },
            "badges": {
                "findings": badges.findings,
                "monthlyCostCents": badges.monthly_cost_cents,
                "versionId": badges.version_id,
            },
            "actions": {
                "canEdit": can_edit,
                "removable": can_edit and not children,
                "allowedChildKinds": sorted(k.type_key for k in all_kinds if node.kind in k.allowed_parents),
                "connectTargets": [
                    {"kind": target, "intents": list(intents)}
                    for target, intents in sorted((kind.connections if kind else {}).items())
                ],
                "companionKinds": list(kind.companions) if kind else [],
            },
        }

    # -- helpers ----------------------------------------------------------------------------------

    async def _snapshot(self, scope: ViewScope) -> GraphSnapshot:
        graph = await self._graph.snapshot(scope.org_id, scope.architecture_id)
        if graph is None:
            raise NotFoundError("Architecture not found", code=policy.ERROR_NOT_FOUND)
        return graph

    async def _kinds_for(self, graph: GraphSnapshot, actions: list[Action]) -> dict[str, KindView]:
        keys = {node.kind for node in graph.nodes.values()} | {
            a.kind for a in actions if isinstance(a, AddAction)
        }
        found: dict[str, KindView] = {}
        for key in sorted(keys):
            kind = await self._kinds.get(key)
            if kind is not None:
                found[key] = kind
        return found


def request_hash(request: ActionRequest) -> str:
    """Canonical hash of the semantic request (actions + base revision), stored in ``source.ref``."""
    body = {
        "baseRevision": request.base_revision,
        "viewId": request.view_id,
        "actions": [{"type": type(action).__name__, **asdict(action)} for action in request.actions],
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:32]


def _refs(actions: list[Action]) -> dict[str, str]:
    refs: dict[str, str] = {}
    for index, action in enumerate(actions):
        if isinstance(action, AddAction):
            ref = action.ref or f"a{index}"
            refs[ref] = temp_id(ref)
        elif isinstance(action, ConnectAction) and action.ref:
            refs[action.ref] = temp_id(action.ref)
    return refs


def _edge(edge: Any, graph: GraphSnapshot, peer_id: UUID) -> dict[str, Any]:
    peer = graph.nodes.get(peer_id)
    return {
        "id": edge.id,
        "peerId": peer_id,
        "peerHandle": peer.handle if peer else None,
        "peerKind": peer.kind if peer else None,
        "intent": edge.intent,
        "actions": list(edge.actions),
        "protocol": edge.protocol,
        "port": edge.port,
    }


def _with_action(issue: dict[str, Any], op_actions: list[int]) -> dict[str, Any]:
    match = _OP_PATH.match(str(issue.get("path") or ""))
    if match is None or int(match.group(1)) >= len(op_actions):
        return dict(issue)
    return {**issue, "actionIndex": op_actions[int(match.group(1))]}


def _can_edit(actor: ActorContext) -> bool:
    if actor.role is not None:
        return role_at_least(actor.role, Role.ENGINEER)
    return actor.has_scope(Scope.ARCH_WRITE)


__all__ = ["ActionRequest", "ActionResult", "ActionService"]
