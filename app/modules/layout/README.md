# `layout` module

> **Status: implemented (29 Nov 2026) — M-LAY-01.** `GET|PUT /v1/architectures/{a}/layout`
> (shared by default, `?mine=true` for the caller's own row), last-write-wins on a layout revision,
> `layout.changed` in the outbox. **A layout write never bumps `graph_heads.revision` and creates no
> version** — that invariant is pinned by a test. `LayoutPort` serves the shared layout to
> `ui_schema`.

Owns **presentation state**: where a component sits on a canvas, how big it is, which edges it
uses, how an edge is routed, what is collapsed or hidden, and the viewport — per architecture
and per view. Layout is **never** semantic state.

## Why it exists

Moving a box must not create an architecture version, change generated Terraform, run a scan
or cost an AI token. The product separates meaning from presentation:

| Document | Versioned | Owner | Changes trigger |
| --- | --- | --- | --- |
| ArchitectureGraph | semantic revisions | `warehouse` | validation, HCL, findings, cost |
| LayoutDocument | last-writer-wins, separate revision | `layout` | re-render only |
| Client session | not persisted | browser | nothing server-side |

See [08 §3.4](../../../../docs/product_context/08-architecture-sync-contracts.md#34-layout) and
[high-level §4](../../../../docs/product_context/high-level.md).

## Responsibilities

- Store one layout document per `(architecture, view)`.
- Store node presentation: `x`, `y`, `w`, `h`, `collapsed`, `pinned`, `z`, optional style.
- Store edge presentation: source/target handles, waypoints, label offset.
- Store viewport (`x`, `y`, `zoom`) and hidden node IDs.
- Support multiple views/lenses (default, network-only, SecOps, …); views never change meaning.
- Apply **last-writer-wins per component** with a separate `layoutRevision`.
- Validate that node/edge IDs refer to components in the architecture (tolerate soft-deleted
  IDs by hiding/flagging, not crashing).
- Serve layouts to the UI/`ui_schema` and broadcast `layout.changed`.
- Support auto-layout ownership: missing/`pinned: false` positions are computed by the client
  (ELK); a manual drag pins the node.
- Keep coordinates relative to the parent container so moving a VPC moves its children.
- Migrate unknown/extra fields safely (`extensions`) rather than dropping them.

## Boundaries (what it does not do)

- **Does not create a graph revision or a version.** Ever. If a request tries to mix semantic
  and layout ops, reject/split it.
- **Does not validate architecture semantics** (parent rules, connection intents, config). It
  only checks that the referenced IDs exist in the architecture’s graph.
- **Does not own evidence, cost, findings or state.** Layout only.
- **Does not own the graph**, components or edges. It references their IDs.
- **Does not compute ELK layouts server-side in the MVP**; the client computes and saves. A
  server-side auto-layout job can be added later without changing the document contract.
- **Does not surface layout conflicts** as architecture conflicts. LWW is silent by design;
  only a `layout.changed` event.
- **Does not decide who may edit.** Authorization/scope is enforced by API dependencies; the
  module enforces tenant scope and view ownership.
- **Does not include coordinates in `.octo`, HCL or evidence.**

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `LayoutDocument` | All views for an architecture | `{architectureId, viewId, revision, updatedAt, updatedBy}` |
| `LayoutView` | One view/lens | Unique per `(architectureId, viewId)`; default view `"default"` |
| `NodeLayout` | Per-component presentation | `x,y,w,h,z,collapsed,pinned,relativeTo,style`; IDs must exist |
| `EdgeLayout` | Per-connection routing | `sourceHandle,targetHandle,waypoints,labelOffset` |
| `Viewport` | Camera | `{x,y,zoom}`; bounded zoom |
| `LayoutRevision` | Monotonic document revision | Increments on every accepted layout write; **not** graph revision |
| `LayoutPatch` | Partial update | Field-level LWW; no semantic ops |
| `Rect` / `Point` | Geometry values | Finite numbers; bounds checked; no NaN/Infinity |

### Document shape (target)

```json
{
  "architectureId": "arc_01J8Z3",
  "viewId": "default",
  "revision": 17,
  "positions": {
    "cmp_01J8Z3K4LAMBDA": {
      "x": 420, "y": 180, "w": 200, "h": 64,
      "collapsed": false, "pinned": true, "z": 2,
      "relativeTo": "parent",
      "style": { "accent": "payments" }
    }
  },
  "edges": {
    "edg_01J8Z5A": {
      "sourceHandle": "right", "targetHandle": "left",
      "waypoints": [ { "x": 520, "y": 212 } ],
      "labelOffset": 0.5
    }
  },
  "viewport": { "x": 0, "y": 0, "zoom": 1 },
  "hidden": ["cmp_..."],
  "updatedAt": "2026-11-27T12:00:00Z",
  "updatedBy": { "type": "user", "id": "usr_..." }
}
```

Rules:

- `pinned: false` or no entry → client auto-layout owns the position.
- `relativeTo: "parent"` (default) means coordinates are relative to the parent container.
- `hidden` hides nodes/companions in this view only; it does not delete them.
- Unknown node IDs are ignored/hidden and reported as warnings; never 500.
- Extra style keys are preserved under `extensions`, not discarded.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | GET/PUT layout schemas | stub |
| `application/services.py` | Load/save/patch layout | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | `LayoutDocument`, view | implemented |
| `domain/value_objects.py` | Rect, point, handles, revision | implemented |
| `domain/exceptions.py` | Stable codes | stub |
| `domain/repositories.py` | Layout repository port | stub |
| `ports/inbound.py` | Layout facade for `ui_schema` | stub |
| `ports/outbound.py` | Architecture/node-existence ports | stub |
| `infrastructure/` | JSONB persistence, mapper | stub |
| `adapters/` | Warehouse/projects adapters | empty |

## Public contract (target)

```python
class LayoutFacade(Protocol):
    async def get_layout(self, architecture_id: str, view_id: str = "default") -> LayoutDTO: ...
    async def save_layout(
        self, architecture_id: str, view_id: str, patch: LayoutPatch, actor: ActorRef
    ) -> LayoutDTO: ...
    async def apply_client_ops(
        self, architecture_id: str, view_id: str, ops: Sequence[LayoutOp], actor: ActorRef
    ) -> LayoutDTO: ...
```

Outbound ports:

- `WarehouseScopePort` — verify the architecture and referenced component/edge IDs.
- `AuditPort` — optional light audit of layout writes (not a semantic audit requirement).
- `LayoutEventPort`/outbox — emit `layout.changed`.

No other module should read layout tables directly; `ui_schema` composes `LayoutFacade` with
the graph/catalog.

## Use cases and business rules

1. **Get layout** — return the document for a view; if absent, return an empty layout with a
   revision and let the client auto-layout. Validate tenant/architecture scope.
2. **Save full layout** — replace a view document; validate IDs/geometry; increment
   `layoutRevision`; LWW; do not touch graph revision; emit `layout.changed`.
3. **Patch layout** — apply a partial set of node/edge/viewport changes; field-level LWW; ignore
   stale patches older than the doc revision when the client supplies a base revision.
4. **Delete a view** — remove a non-default view; default view cannot be deleted (empty it).
5. **Add/move/resize** — validate finite coordinates, positive dimensions, z-order bounds,
   parent-relative semantics.
6. **Collapse/expand/hide/pin** — presentation flags; no graph effect.
7. **Handle deleted nodes** — if the graph soft-deletes a node, keep the layout entry for
   restore but hide/flag it; never fail the whole document.
8. **Auto-layout result** — the client may save computed positions; server does not need ELK in
   the MVP.
9. **Debounce/coalesce** — the API should accept reasonably coalesced updates; the server may
   apply the last write. WebSocket `layout.changed` is at-least-once.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/layout?view=default` | Read layout |
| `PUT` | `/v1/orgs/{orgId}/architectures/{a}/layout` | Save layout (full document) |
| `PATCH` | `/v1/orgs/{orgId}/architectures/{a}/layout` | Partial layout patch (P1) |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/layout/views` | List views (P1) |

WebSocket: `layout.changed` with `{architectureId, viewId, revision, patch}`. Layout updates
never produce `version.created` or `graph.patched`.

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `layout.changed` | Any accepted layout write | open clients, `ui_schema` cache |

No Temporal workflow. Layout writes are small and synchronous. If a future auto-layout service
is added, it must still write layout only.

## Data ownership

Implemented in Postgres schema **`layout`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#layout).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `layout.layouts` | `LayoutDocument` | `LayoutRow` (PK `id`) | `(architecture_id, view_id, user_id)` |

## Dependencies and collaboration

- **Consumes:** `projects`/`warehouse` (architecture and node/edge existence/scope),
  `identity` (actor), audit optional.
- **Exposed to:** `ui_schema` (compose view models), the frontend through the API, realtime.
- **Never:** calls `warehouse` to write components; imports warehouse repositories; bumps graph
  revisions; writes versions/evidence.
- **Cross-module rule:** read-only scope checks via inbound ports/adapters.

## Invariants and security

- Layout never changes semantics, generated code, evidence or a version.
- Layout revision is independent of graph revision; never use it in a change set.
- LWW only; no conflict UI.
- Coordinates are finite and bounded; dimensions positive; no NaN/Infinity.
- Node/edge IDs must belong to the architecture; cross-tenant IDs are rejected/ignored with 404
  at scope check.
- Hidden is per view, not deletion.
- No customer data or secrets in style keys.
- Payload size capped (e.g. 2 MB per document) to prevent abuse.

## Testing focus

- Saving layout does **not** increment graph revision or create a version.
- LWW: two writers, last write wins; `layoutRevision` increases.
- Missing node IDs are tolerated and flagged; cross-tenant IDs rejected.
- Geometry validation (negative size, NaN, zoom bounds, z-order).
- Multiple views are independent; default view cannot be deleted.
- Soft-deleted node layout is retained and hidden on restore.
- Event emitted once per accepted write; no semantic event.
- Payload cap and pagination/size limits.

## Open questions / next steps

1. **View ownership:** are views user-defined, org-defined or fixed lenses in the MVP? Product
   mentions lenses; fixed `default` + optional named views is enough.
2. **History:** retain layout revisions for undo? 08 says LWW and not semantic-versioned; an
   optional short history is acceptable but must not become a version.
3. **Server auto-layout:** client ELK now; decide whether the server ever computes layout (for
   agents that cannot place nodes). Agents must never set coordinates per the product.
4. **Patch protocol:** field-level JSON merge patch vs typed layout ops. Prefer typed ops for
   validation and observability.
5. **Style tokens:** free-form style vs a constrained theme schema. Constrain to prevent CSS
   injection in the UI.
6. **Coordinate model:** relative-to-parent is chosen; verify with the canvas implementation and
   edge routing.

## Related

- [Modules index](../README.md) · [Warehouse](../warehouse/README.md) · [UI schema](../ui_schema/README.md)
- [Sync contracts §3.4](../../../../docs/product_context/08-architecture-sync-contracts.md#34-layout)
- [UI contract](../../../../docs/product_context/ui-contract.md)
- [Backend architecture](../../../docs/architecture.md)


## Geometry ownership

`layout` owns stored positions and the `pinned` flag. `ui_schema` reads the shared layout and
resolves the canvas document: `pinned: true` boxes are authoritative; non-pinned stored positions
are seed hints that the backend may pack to avoid overlaps. Layout writes never touch the graph or
`ui_schema`; `ui_schema` never persists geometry.
