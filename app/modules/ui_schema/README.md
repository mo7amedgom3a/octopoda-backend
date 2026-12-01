# `ui_schema` module

> **Actions + component record implemented (1 Dec 2026).**
> `POST /v1/architectures/{a}/ui/actions` — `{baseRevision, dryRun, viewId, actions[]}` with
> `add | update | move | position | connect | disconnect | remove` (client `ref`s link actions in one
> batch). Semantic actions → one change set through the warehouse `ChangeSetPort` (origin `canvas`,
> Idempotency-Key, 409 stale, stored rejections; a retried key is answered from the stored change
> set, a different body is 409). `position` merges into the shared layout (LWW) and never bumps the
> revision. Warehouse issues come back with `actionIndex`. Response: `applied, revision, idMap
> (ref → cmp_/edg_), ops, issues, layoutRevision`.
> `GET /v1/architectures/{a}/components/{c}/ui` — component, parent/owner/children/companions,
> `config {effective, overrides, defaults, injected}`, form schema, per-path provenance,
> in/outbound connections, badges (open findings by severity, monthly cost), and
> `actions {canEdit, removable, allowedChildKinds, connectTargets, companionKinds}`.
> Translator: `application/controllers.py` (pure); service: `application/actions.py`.


> **Status: implemented (29 Nov 2026); backend-owned geometry added 30 Nov 2026.** `GET
> /v1/architectures/{a}/view` composes the `DynamicComponent` tree (graph ⊕ catalog kinds ⊕ shared
> layout), resolves non-overlapping boxes and numeric margins/padding, and returns a layout hash.
> `GET …/view/kinds/{kind}` merges the kind's JSON Schema with its field hints. Stateless: it stores
> nothing, and the effective config is `defaults ⊕ overrides ⊕ injected`. `controllers.py` (UI
> action → change set) stays planned.

Owns **backend-driven UI read models**: component view models with `ui / resource / parent /
children / version` paths, inspector form schemas derived from the catalog, and controllers that
translate UI actions into change-set operations.

## Why it exists

The product must not hardcode a form per cloud resource. A component is dynamic: its UI state,
resource config, parent/child dependencies and version come from the backend. The frontend
renders from these paths (similar to a structured content system), so adding a kind is a catalog
change, not a frontend release.

See [UI contract](../../../../docs/product_context/ui-contract.md) and
[high-level §7](../../../../docs/product_context/high-level.md).

## Responsibilities

- Build **component view models** from the graph + layout + catalog:
  - `ui`: position, size, color, handles, layout spacing (from `layout`), plus read-only
    presentation hints.
  - `resource`: effective config + editable overrides + schema-driven field metadata.
  - `parent`: `parentId` and containment context.
  - `children`: child IDs for containers.
  - `version`: graph/kind/version metadata.
- Build **inspector form schemas** from catalog `configSchema` + UI hints:
  field order, labels, widgets, enum options, min/max, required, defaults, help text,
  sensitivity.
- Provide **read views** for the canvas/graph: nodes, edges, containers, badges (findings/cost),
  sync indicators, provenance, without leaking internal fields.
- Translate **UI actions** into the same typed change-set ops as DSL/import/agent:
  add/update/remove/reparent component, add/update/remove edge, accept a fix, etc.
- Compose read models across graph/layout/catalog/projects without owning their data.
- Provide optimistic concurrency metadata (`revision`, `etag`) and stable paths.
- Keep output camelCase and versioned; hide fields the actor cannot see.
- Cache derived view models where safe; invalidate on graph/layout/catalog events.

## Boundaries (what it does not do)

- **Does not persist business state.** It derives read models; no tables for graph/components.
- **Does not write the graph.** UI actions go through the warehouse change-set pipeline.
- **Does not own layout.** It reads layout from `layout`; writes go to `layout`.
- **Does not own catalog schemas.** It reads the catalog and maps schema → form; no hardcoded
  field lists.
- **Does not validate business rules.** Validation is warehouse/catalog; UI validation is
  convenience only.
- **Does not render UI or ship React components.** It returns data.
- **Does not make authorization decisions** beyond filtering fields; API deps/auth enforce
  permissions.
- **Does not expose secrets/sensitive config** (passwords, secret ARNs are references, cloud
  credentials never exist).
- **Does not own versions/evidence.** It may include read-only summaries.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `GraphView` | Read model for a canvas load | Nodes/edges/containers + revision + layout revision |
| `ComponentViewModel` | One component rendered | `ui`, `resource`, `parent`, `children`, `version` |
| `ViewModelPath` | Stable field path | `vpc.ui.pos.x`, `lambda.resource.memoryMb`, `subnet.parent.parentId`, `vpc.children.childIds` |
| `FormSchema` | Inspector schema | Derived from catalog; stable field IDs; no business rules |
| `FieldSchema` | One form field | type/widget/enum/default/required/help/readOnly |
| `UiAction` | Frontend intent | Typed; maps to change-set ops |
| `UiActionMapping` | Action → ops | Deterministic; no direct persistence |
| `ContainerView` | Container/group | Children, collapsed state, containment affordances |
| `ProvenanceView` | “Why is this here?” | Path, authority, source, ref, timestamp |
| `Badge` | Findings/cost/sync | Read-only summaries with counts/links |

### View model shape (target)

```json
{
  "id": "cmp_01J8Z3K4LAMBDA",
  "type": "node",
  "revision": 42,
  "layoutRevision": 17,
  "ui": {
    "edges": { "left": true, "right": true, "top": true, "bottom": true },
    "position": { "x": 420, "y": 180 },
    "size": { "width": 200, "height": 64 },
    "color": { "background": "...", "border": "...", "text": "..." },
    "layout": { "autoMargin": true, "autoPadding": true },
    "collapsed": false,
    "hidden": false
  },
  "resource": {
    "kind": "aws_lambda_function",
    "kindVersion": 1,
    "overrides": { "runtime": "python3.12", "memoryMb": 1024 },
    "effective": { "runtime": "python3.12", "memoryMb": 1024, "timeoutSec": 15 },
    "form": { "fields": [ ... ] }
  },
  "parent": { "parentId": "cmp_..." },
  "children": { "childIds": [] },
  "version": { "graphRevision": 42, "headVersionId": "ver_..." },
  "badges": { "findings": { "critical": 0, "high": 1 }, "cost": { "amountCents": 480 } },
  "provenance": [ { "path": "/resource/overrides/memoryMb", "authority": "user", "source": "dsl", "ref": "orders.octo:14" } ]
}
```

Rules:

- `ui` geometry is backend-resolved from `layout`; never stored in the graph. Pinned boxes are
  authoritative; unpinned stored positions are seed hints.
- `ui.layout.margin`/`padding` are numeric; `autoMargin`/`autoPadding` switch them to zero.
- `resource.effective` is computed (defaults ⊕ overrides ⊕ injected); `overrides` is editable.
- Container types (`container`/`hybrid`) include `childIds`; nodes have none.
- `provenance` is read-only and per changed path.
- Field visibility is filtered by role/scope; internal IDs may be omitted.
- Paths are stable API contract; frontend may address `vpc.ui.pos` etc.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Canvas view + form schema routes | implemented |
| `api/schemas.py` | View/form/action schemas | implemented |
| `application/services.py` | Build views/forms, dispatch actions | implemented (actions planned) |
| `application/view_models.py` | Component/graph view models | implemented |
| `application/auto_layout.py` | Deterministic packing, margin/padding, diagnostics | implemented |
| `application/form_schema.py` | Catalog schema → form schema | implemented |
| `application/controllers.py` | UI action → change-set ops | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | View/value objects | stub |
| `domain/value_objects.py` | Path, field, widget | stub |
| `ports/inbound.py` | UI facade | stub |
| `ports/outbound.py` | Warehouse/catalog/layout/projects/evidence ports | stub |
| `infrastructure/` | Caching only (if any) | stub |
| `adapters/` | Module adapters | empty |

## Public contract (target)

```python
class UiSchemaFacade(Protocol):
    async def graph_view(self, architecture_id: str, view_id: str, actor: ActorRef) -> GraphView: ...
    async def component_view(self, component_id: str, actor: ActorRef) -> ComponentViewModel: ...
    async def form_schema(self, kind: str, version: int | None) -> FormSchema: ...
    async def apply_action(self, action: UiAction, actor: ActorRef) -> ChangeSetResult: ...
```

Outbound ports: `WarehousePort` (graph/provenance/change set), `CatalogPort` (schema/rules),
`LayoutPort` (geometry), `ProjectsPort` (scope/head), `EvidencePort`/`SyncPort` (badges, optional).

## Use cases and business rules

1. **Load canvas view** — graph snapshot + layout + head version + badges; paginate/virtualize
   for large graphs; return `revision`/`layoutRevision` for optimistic updates.
2. **Open component** — full record, effective config, form schema, parent/children, provenance,
   evidence/cost summaries, version history links.
3. **Render inspector** — map catalog schema to ordered fields/widgets; required/default/
   readOnly/sensitive; no hardcoded resource fields.
4. **Add component** — UI action → `component.add` op; parent from the drop target; server
   validates (no direct create).
5. **Edit field** — action → `component.update` with JSON Pointer path and previous value; server
   authority/conflict checks.
6. **Reparent** — drag into/out of a container → `component.reparent`; invalid placement returns
   a reason and one-click fix (from catalog/policy).
7. **Connect** — drag an edge → `edge.add` with intent; invalid pairs return alternatives.
8. **Delete** — action → `component.remove`/`edge.remove`; destructive approval policy applies.
9. **Layout actions** — position/resize/collapse/pin go to `layout` (LWW), **not** through the
   semantic change set. The UI may batch them.
10. **Apply fix** — a finding’s fix template → proposal/change set; same validation.
11. **Provenance panel** — path, authority, source/ref, timestamp, link to change set/version.
12. **Permissions** — filter fields/actions by role/scope; UI hiding is not authorization.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/ui?view=default` | Canvas/graph view model |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/components/{id}/ui` | Component view + form + provenance |
| `GET` | `/v1/catalog/{kind}/form` | Form schema for a kind (may live in catalog) |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/ui/actions` | Translate UI action to change-set ops (or apply) |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/layout` | Layout (owned by layout; link only) |

Some endpoints may be thin aliases over warehouse/layout/catalog. Keep one owner per path; do
not duplicate graph routes in both warehouse and ui_schema.

## Events and workflows

No domain events. Read models can cache and invalidate on `graph.patched`, `layout.changed`,
`catalog.updated`, `version.created`, `evidence.attached`. No Temporal workflows.

## Data ownership

None. No tables; optional cache entries keyed by `(architecture, revision, layout_revision,
catalog_version, actor role)`. Cache is disposable and must never become a second source of
truth. Do not persist view models across requests unless invalidation is proven.

## Dependencies and collaboration

- **Consumes:** `warehouse` (graph/provenance/change set), `catalog` (schema/rules), `layout`
  (geometry), `projects` (scope/head), optionally `evidence`/`sync` (badges).
- **Exposed to:** frontend/API only. No module should call `ui_schema`.
- **Never:** writes graph/layout; owns schemas; duplicates validation; leaks fields.
- **Flow:** UI → `ui_schema` read/action → warehouse validation/apply → events → UI refresh/patch.

## Invariants and security

- Read-only except for dispatching actions to the owning module; no direct persistence.
- UI state never changes semantics/version.
- Forms are generated from the catalog; no hardcoded per-kind fields.
- Server-side validation and authorization; never trust client paths/IDs.
- Hide secrets/sensitive fields; never send cloud credentials (they do not exist).
- Stable view-model paths and IDs; additive changes only within a version.
- Tenant scoping and field-level filtering; cross-tenant 404.
- Optimistic concurrency metadata is present; no last-write-wins for semantic actions.
- Large graphs: bounded payloads, pagination/virtualization hints.

## Testing focus

- View-model snapshots for all 8 kinds: container, node, hybrid.
- Form schema generation from catalog (field order/widgets/required/defaults/readOnly).
- UI action → exact ops mapping; no direct writes; invalid action rejected.
- Layout vs semantic separation: drag does not bump graph revision/version.
- Provenance and badges correct for a version.
- Field filtering by role/scope; no internal/sensitive leakage.
- Cross-tenant architecture/component access → 404.
- Large graph payload bounds.
- Cache invalidation on events.

## Open questions / next steps

1. **Action execution model:** does `ui/actions` apply directly (trusted canvas) or return ops
   for a separate changeset call? Prefer returning ops + a thin apply option for trusted users.
2. **View model granularity:** full graph on connect vs patches; align with WebSocket protocol.
3. **Form schema ownership:** `catalog` returns schema; `ui_schema` maps to widgets. Keep the
   mapping here, the raw schema there.
4. **Caching:** per-request composition may be fast enough; add a cache only with measured need
   and reliable invalidation.
5. **Field-level permissions:** product may need role lenses; define now or defer.
6. **Container/hybrid semantics:** confirm with canvas library (React Flow subflows).
7. **UI action taxonomy:** freeze a typed enum and version it; avoid unstructured JSON.
8. **Component badges:** findings/cost are version-specific; ensure the displayed version is
   explicit.

## Related

- [Modules index](../README.md) · [Warehouse](../warehouse/README.md) · [Layout](../layout/README.md) · [Catalog](../catalog/README.md)
- [UI contract](../../../../docs/product_context/ui-contract.md)
- [High-level §7](../../../../docs/product_context/high-level.md)
- [Backend architecture](../../../docs/architecture.md)
