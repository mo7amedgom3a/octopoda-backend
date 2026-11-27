# `warehouse` module

> **Status: scaffold.** Registered as the `warehouse` context. The change-set package, domain
> model, application services, repositories and routes are docstring stubs. This README is the
> design contract for the most important module in the backend.

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers exist; see [Data ownership](#data-ownership). Repositories,
> services and routes are still stubs.

The warehouse is **the canonical architecture graph and the only writer of semantic state**.
Every authoring path — canvas, DSL, import, template, agent, MCP — produces the same typed
**change set**, and this module validates and applies it atomically.

If you remember one rule: **no component, route, adapter or agent writes graph tables directly**.

## Why it exists

A warehouse without a single writer becomes a set of tools syncing to each other, which is the
problem Octopoda replaces. This module enforces the product invariants:

| ID | Invariant |
| --- | --- |
| I1 | One canonical graph per architecture; all views are projections |
| I2 | The server is the only writer |
| I3 | Every semantic change is a typed change set (base revision, actor, source, idempotency) |
| I4 | Optimistic concurrency; stale edits are rejected or explicitly rebased |
| I5 | Field-level provenance and authority; no silent overwrite of user fields |
| I6 | Layout is separate (handled by `layout`, not here) |
| I7 | Versions are immutable; restore is a proposal |
| I8 | No apply to cloud accounts |
| I9 | Zero customer cloud credentials |
| I10 | No silent loss: unknown, partial, duplicate and failed changes are preserved and visible |

Full contract: [08 §2–§7](../../../../docs/product_context/08-architecture-sync-contracts.md).

## Responsibilities

- Store and serve the **graph** for an architecture: components (nodes), connections (edges),
  containment, config layers, provenance, lifecycle.
- Own **component records**: stable ID, handle, kind/version, provider/category, parent,
  overrides/injected config, ownership metadata, source refs, evidence refs, lifecycle.
- Own **connections**: directed edges with intent, protocol, actions, config, provenance.
- Validate every change against the catalog and graph rules.
- Apply change sets **atomically** with revision increment and append-only change log.
- Enforce **optimistic concurrency** and **idempotency**.
- Detect **conflicts** by field authority; expose both sides, resolution options and reasons.
- Maintain **field-level provenance** (authority, source, ref, timestamp).
- Own **proposals**: create/list/get/accept/reject; proposals are change sets not yet applied.
- Restore: orchestrate a restore proposal from an immutable version snapshot.
- Emit events: `graph.patched`, `change_set.status`, `conflict.detected`,
  `proposal.created/updated`.
- Hand immutable snapshots to `versions` and coordinate version creation.
- Soft-delete components/edges; retain evidence and audit references.
- Serve component records with “why is this here?” provenance for the UI.

## Boundaries (what it does not do)

- **Does not own layout.** Positions/sizes/viewport are in `layout`; a layout update never
  increments the graph revision. A change set with only layout ops must be rejected here.
- **Does not own versions.** It asks `versions` to freeze a snapshot; versions stores it. The
  warehouse never edits a version and restore never overwrites the head.
- **Does not render Terraform/DSL.** `dsl` prints `.octo`; `terraform` renders HCL. The
  warehouse provides the graph and effective config.
- **Does not parse imports or run scanners.** `terraform`/`evidence` produce change sets and
  evidence.
- **Does not own catalog definitions.** It calls `catalog` for kind schemas, parents and edge
  rules.
- **Does not own projects/architectures metadata.** It validates scope through `projects`.
- **Does not authenticate users.** It receives an `ActorContext` and scope; `identity` owns auth.
- **Does not apply to a cloud account.** No `terraform apply`, no cloud SDK writes.
- **Does not decide product policy alone.** Org policies may add validation rules, but the
  pipeline and stable codes live here.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `ArchitectureGraph` | Head graph for one architecture | Nodes/edges maps keyed by stable IDs; revision; no coordinates |
| `Component` | Atomic record | Stable `cmp_…`; handle unique per architecture; kind must exist; one parent; lifecycle |
| `ComponentId` / `Handle` | Identity vs human key | ID never changes; handle may rename (rename ∉ delete/recreate) |
| `ComponentConfig` | `overrides` + `injected` | Only non-default overrides from users; effective = catalog defaults ⊕ overrides ⊕ injected |
| `ProvenanceEntry` | Field-level origin | `{path, authority, source, ref, at}`; append-only; latest wins for display |
| `Authority` | `user`, `terraform`, `cloud`, `derived`, `evidence` | Conflict policy depends on it |
| `Lifecycle` | `proposed`, `active`, `deprecated`, `deleted` | Soft delete; evidence retained |
| `Connection` / `Edge` | Directed relationship | `from`/`to` active components; intent allowed; actions valid |
| `EdgeIntent` | `routes_to`, `invokes`, `reads_from`, `writes_to`, `reads_writes`, `triggers`, `publishes_to`, `subscribes_to`, `uses_identity`, `secured_by`, `egress_to` | Final vocabulary is ADR D2; API may map a smaller set |
| `GraphRevision` | Monotonic revision per architecture | Server is ordering authority; never moves backwards |
| `ChangeSet` | Typed mutation envelope | `id`, `baseRevision`, `actor`, `source`, `idempotencyKey`, `ops`, status |
| `ChangeOp` | `component.add/update/reparent/remove`, `edge.add/update/remove`, `layout.update` (delegated), `evidence.attach`, `version.create`, `proposal.resolve` | Atomic; validated in order |
| `ValidationIssue` | Stable code + path + severity | Warnings don’t block; violations do |
| `Conflict` | Field authority / concurrent / structural | Both sides + provenance; never silent overwrite |
| `Proposal` | Unapplied change set + rationale/diff | Always human/policy approval; accepted → apply |
| `ChangeLogEntry` | Append-only applied-change record | Reconstructable; idempotency key unique |
| `GraphSnapshot` | Immutable serialized graph | Content hash; handed to versions |

### Effective configuration

```
effective = catalog.defaults(kind)
          ⊕ component.config.overrides
          ⊕ component.config.injected
```

- `overrides` is what `.octo`/UI writes; only non-defaults.
- `injected` is derived from companions/connections; users cannot edit it directly; it is
  recomputed on every semantic change.
- `computed` (ARN, cost, findings) is never stored as config; it is evidence/projection data.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Graph/change-set/proposal schemas | stub |
| `api/dependencies.py` | Auth/scope/service wiring | stub |
| `application/services.py` | Graph reads, change-set submit/validate, proposals | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | Graph, component, connection | implemented |
| `domain/value_objects.py` | IDs, handles, config, intent, authority | implemented |
| `domain/provenance.py` | Field authority/provenance rules | stub |
| `domain/events.py` | Domain events | stub |
| `domain/exceptions.py` | Stable codes | stub |
| `domain/repositories.py` | Graph/change-set/proposal repository ports | stub |
| `domain/change_set/` | **Change-set protocol** | stub; see [README](domain/change_set/README.md) |
| `ports/inbound.py` | `WarehouseFacade` for other modules | stub |
| `ports/outbound.py` | Catalog, projects, versions, audit ports | stub |
| `infrastructure/models.py`, `mappers.py`, `repositories.py` | Persistence | models + mappers implemented; repositories stub |
| `adapters/catalog_adapter.py` | Catalog inbound-port adapter | stub |

## The write pipeline

Every change set passes through, in order:

1. **Schema** — envelope and ops are valid for their type.
2. **Authorization** — actor may write this architecture; token scope; role.
3. **Revision** — `baseRevision` equals the current graph revision, or an explicit rebase is
   safe.
4. **Catalog** — kind/config/parent/companion/edge rules (via `CatalogPort`).
5. **Graph** — one parent, no containment cycles, edges reference active components, intents
   valid, no duplicate handles.
6. **Policy** — org rules (region allowlist, no public DB, destructive approval).
7. **Conflict** — field authority, concurrent edits, stale import.
8. **Apply** — one transaction: ops, `revision + 1`, change log, outbox; then version snapshot
   if requested.

Any failure → no partial writes; change set `rejected` with stable code + paths.

### Status machine

```
proposed → validated → approved? → applied
     ↘ rejected
     ↘ conflicted → resolution change set
     ↘ superseded
```

- Direct user edits may skip `approved` unless destructive/policy-relevant.
- Imports and agents always require a proposal + human/policy approval.
- `applied` is terminal; replaying the same idempotency key returns the original result.

### Concurrency and idempotency

- `baseRevision` mismatch → `409` with the current revision and conflicting paths.
- Rebase only if the ops do not touch paths changed since the base; otherwise reject.
- `Idempotency-Key` is unique per change set; replay is a no-op returning the original result.
- The server revision is the only ordering authority; adapter timestamps are hints.
- Webhooks/events are at-least-once; consumers dedupe by event ID.

### Proposals

- A proposal is a change set + title, rationale, author, diff, estimate/finding deltas.
- Created by imports/agents/MCP or by a human “save for review”.
- Accepting applies it (rebasing if needed) and creates a version; rejecting closes it with a
  reason. Expired unresolved conflicts may become `superseded` after 14 days (policy).
- A proposal never bypasses validation; the same pipeline applies.

### Restore

`POST /architectures/{a}/versions/{v}/restore` is orchestrated here:

1. read the immutable snapshot through the `versions` port,
2. build a restore change set against the current head,
3. create a **proposal** (not an apply),
4. on acceptance, apply through the normal pipeline and create a new version.

Never overwrite or delete the version being restored.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}` | Metadata + head revision (may live in projects) |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/graph?revision=` | Graph snapshot (head or version) |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/components/{componentId}` | Component record + provenance |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/changesets` | Submit a change set |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/changesets/validate` | Dry-run validation |
| `GET` | `/v1/change-sets/{changeSetId}` | Status/validation/diff |
| `POST` | `/v1/change-sets/{changeSetId}/approve` | Approve |
| `POST` | `/v1/change-sets/{changeSetId}/reject` | Reject with reason |
| `POST` | `/v1/change-sets/{changeSetId}/resolve` | Resolve a conflict |
| `GET`, `POST` | `/v1/orgs/{orgId}/architectures/{a}/proposals` | List/create proposals |
| `GET` | `/v1/proposals/{proposalId}` | Proposal + diff + evidence |
| `POST` | `/v1/proposals/{proposalId}/accept` / `reject` | Accept/reject |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/versions/{v}/restore` | Restore as proposal |

Contract: [API/data structures](../../../../docs/product_context/api-data-structure.md) and
[08 §8](../../../../docs/product_context/08-architecture-sync-contracts.md#8-api-and-event-surface).
Exact paths are being finalized; keep the change-set semantics fixed even if the URL changes.

## Events and workflows

| Event | When | Payload (target) |
| --- | --- | --- |
| `graph.patched` | Change set applied | `{revision, ops, changedIds}` |
| `change_set.status` | Status change | `{changeSetId, status, validation}` |
| `conflict.detected` | Conflict found | `{changeSetId, paths, sides}` |
| `proposal.created` / `proposal.updated` | Proposal lifecycle | `{proposalId, architectureId, status, diff}` |
| `version.created` | Version frozen (emitted by versions) | `{versionId, number, revision}` |

No Temporal workflow is required for a normal apply; keep it synchronous and fast (p95 ≤ 500 ms).
Long validation (sandbox plan/scans) belongs to `evidence`. A repair/rebase workflow can be
added later if the pipeline grows external steps.

## Data ownership

Implemented in Postgres schema **`warehouse`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#warehouse).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `warehouse.change_sets` | `ChangeSet` | `ChangeSetRow` (PK `id`) | `(org_id, idempotency_key)` |
| `warehouse.component_revisions` | `ComponentRevision` | `ComponentRevisionRow` (PK `id`) | `(architecture_id, content_hash)` |
| `warehouse.components` | `Component` | `ComponentRow` (PK `id`) | `(architecture_id, handle)` |
| `warehouse.conflicts` | `Conflict` | `ConflictRow` (PK `id`) | — |
| `warehouse.connection_revisions` | `ConnectionRevision` | `ConnectionRevisionRow` (PK `id`) | `(architecture_id, content_hash)` |
| `warehouse.connections` | `Connection` | `ConnectionRow` (PK `id`) | — |
| `warehouse.graph_heads` | `GraphHead` | `GraphHeadRow` (PK `architecture_id`) | — |
| `warehouse.proposals` | `Proposal` | `ProposalRow` (PK `id`) | `(change_set_id)` |
| `warehouse.provenance` | `ProvenanceRecord` | `ProvenanceRow` (PK `id`) | `(subject_id, path)` |
| `warehouse.revisions` | `RevisionEntry` | `RevisionRow` (PK `architecture_id, revision`) | — |

## Dependencies and collaboration

- **Consumes:** `catalog` (rules/defaults), `projects` (scope), `versions` (freeze snapshot),
  `identity` (actor), `audit` (append), outbox/realtime.
- **Exposed to:** `layout` (node IDs/existence), `dsl` (print/apply), `terraform` (propose
  import, read source refs), `evidence` (target validation), `git_integration` (proposal/diff),
  `agents`/`mcp` (read/propose/validate), `ui_schema` (read models), `versions` (snapshot
  creation/read), `audit`.
- **Never:** lets another module import its repositories/ORM; accepts direct writes; lets layout
  ops bump the graph revision; lets a client set provenance or `computed`.
- **Cross-module calls:** through `ports/inbound.py` and consumer adapters only.

## Invariants and security

- The graph is the only semantic source; all projections (DSL/HCL/UI) derive from it.
- The server assigns IDs and revisions; clients cannot choose or reuse them.
- Every op is validated against the catalog; no “escape hatch” for UI/agent writes.
- `user` authority is never overwritten silently; conflicts expose both sides.
- Soft delete: components/edges disappear from active reads but evidence/audit remain.
- Tenant isolation: every query scoped by org/architecture; cross-tenant 404.
- No secrets in config/source refs; `plan.json` is sanitized upstream by `terraform`.
- No coordinates, no layout side effects.
- Errors use stable `OCTO_WH_*` codes and paths; no partial apply.
- Proposal acceptance enforces approver permissions; an agent cannot approve its own proposal.

## Testing focus

Property-based and contract tests are essential here:

- **Atomicity:** an invalid op leaves no rows/revision change.
- **Idempotency:** replaying the same key returns the same result, no duplicate revision.
- **Concurrency:** stale base → 409; rebase only when safe; no lost update.
- **Authority:** user field vs terraform proposal → conflict, both sides, resolution.
- **Validation:** schema, catalog, parent/cycle, edge intents, duplicate handles, tenant scope.
- **Apply:** revision increments exactly once; change log matches ops; outbox event.
- **Provenance:** per-path entries; latest display; history in change log.
- **Soft delete:** edges/evidence handling; restore proposal.
- **Snapshots:** hash stable, canonical ordering, version pointer.
- **Performance:** p95 ≤ 500 ms at 100 concurrent users (load test).
- **No silent loss:** unknown kind preserved as generic; partial import flagged.

## Open questions / next steps

1. **Ops naming** (D2): product uses `component.add`; API types use `addNode`. Pick one internal
   model and map at the edge.
2. **Version transaction boundary** (D4): graph apply + snapshot pointer in one transaction? See
   [architecture §15](../../../docs/architecture.md#15-decisions-to-record-as-adrs).
3. **Proposal ownership:** this module owns proposals; confirm no separate module is needed.
4. **Head version pointer:** owned by `projects` or `versions`? Decide one writer (D3).
5. **Snapshot storage:** JSONB + S3 dual write vs S3 only with a cache.
6. **Policy engine:** in-process Python rules for MVP vs OPA later; keep rule codes stable.
7. **Graph read model:** assemble from normalized tables or a JSONB snapshot per revision? A
   hybrid (normalized writes + snapshot reads) is likely for performance.
8. **Idempotency store:** database unique key vs Redis with DB fallback. Database is durable;
   prefer it for correctness.

## Related

- [Change-set protocol](domain/change_set/README.md)
- [Catalog](../catalog/README.md) · [Versions](../versions/README.md) · [Layout](../layout/README.md)
- [Modules index](../README.md) · [Architecture](../../../docs/architecture.md)
- [Sync contracts](../../../../docs/product_context/08-architecture-sync-contracts.md)
- [API/data structures](../../../../docs/product_context/api-data-structure.md)
