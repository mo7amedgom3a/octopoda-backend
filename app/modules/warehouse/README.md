# `warehouse` module

> **Status: implemented (29 Nov 2026) — P2, tickets M-WH-01 → M-WH-04.** Change-set
> submit/validate/apply, the head-graph and component reads, the real `WarehousePort`, field-level
> provenance + authority conflicts, and proposals are live: 10 routes, 99 new tests
> (`make test` = 413). Build plan, work packages and the decisions taken where the plan met the
> code: [PLAN.md](PLAN.md). This README remains the design contract; the code enforces it.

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
| `ChangeOp` | `component.add/update/reparent/remove`, `edge.add/update/remove`, `layout.update` (delegated), `evidence.attach`, `version.create`, `proposal.resolve` | Atomic; validated in order. `component.add` accepts `parentId`, `ownedById` (a declared catalog companion) and `extensions` |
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
| `api/router.py` | 10 routes (change sets, graph, components, proposals) | implemented |
| `api/schemas.py` | Graph/change-set/proposal schemas + public-id op mapping | implemented |
| `api/dependencies.py` | (wiring lives in `app/api/deps.py`, the composition root) | unused |
| `application/services.py` | submit/validate/get, resolve, proposals | implemented |
| `application/queries.py` | `WarehousePort` implementation (graph, blast radius, propose) | implemented |
| `application/validation.py` | plan + catalog + structural + JSON-Schema validation | implemented |
| `application/dto.py`, `application/policy.py`, `application/serialization.py` | reads/outputs, authz, public ids | implemented |
| `application/commands.py` | command objects — not needed: the envelope *is* the command | unused |
| `domain/entities.py` | Graph, component, connection, change set, proposal, conflict | implemented |
| `domain/value_objects.py` | IDs, handles, config, intent, authority | implemented |
| `domain/change_set/` | **Change-set protocol** (envelope, ops, pipeline, validators, conflict) | implemented |
| `domain/catalog.py` | `KindSnapshot`: what validation needs from a catalog kind | implemented |
| `domain/graph.py` | blast radius / descendants (pure traversal) | implemented |
| `domain/provenance.py` | authority per origin, protected paths | implemented |
| `domain/events.py` | outbox event names | implemented |
| `domain/exceptions.py` | `PlanError` (a change set that cannot be planned) | implemented |
| `domain/repositories.py` | Graph/change-set/provenance/proposal/conflict ports | implemented |
| `ports/inbound.py` | `WarehousePort` + DTOs for other modules | implemented |
| `ports/outbound.py` | Catalog and projects ports | implemented |
| `infrastructure/models.py`, `mappers.py` | Persistence | implemented |
| `infrastructure/repositories.py` | SQL repositories | implemented |
| `adapters/catalog_adapter.py` | `CatalogPort` → `KindSnapshot`, cached per request | implemented |
| `adapters/projects_adapter.py` | `ProjectsFacade` → `ProjectsScope` (for `propose`) | implemented |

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

## API

Implemented (10 routes, flat single-resource paths — decision WH1). Collections are nested under
the architecture; a stored resource is addressed flat because the row carries its tenant and the
composition root re-checks it.

| Method | Path | Who | Purpose |
| --- | --- | --- | --- |
| `POST` | `/v1/architectures/{a}/change-sets` | engineer / `arch:write` | Submit and apply atomically; `Idempotency-Key` **required** |
| `POST` | `/v1/architectures/{a}/change-sets/validate` | engineer / `arch:write` | Dry run: same pipeline, nothing persisted |
| `GET` | `/v1/change-sets/{cs}` | viewer / `arch:read` | Status, validation, applied revision, conflict paths |
| `POST` | `/v1/change-sets/{cs}/resolve` | engineer / `arch:write` | `mine` or `theirs` (`merge` → 400) |
| `GET` | `/v1/architectures/{a}/graph` | viewer / `arch:read` | Head graph: live components + connections |
| `GET` | `/v1/architectures/{a}/components/{c}` | viewer / `arch:read` | Component record + per-path provenance |
| `GET`, `POST` | `/v1/architectures/{a}/proposals` | viewer / `arch:propose` | List / propose (validated, never applied) |
| `GET` | `/v1/proposals/{p}` | viewer / `arch:read` | Diff, impact, validation |
| `POST` | `/v1/proposals/{p}/accept` | **person** (engineer+) | Applies at the head; stale base → 409 |
| `POST` | `/v1/proposals/{p}/reject` | **person** (engineer+) | Reason required; the change set is kept |

`POST /change-sets` answers `200 {changeSet, revision, idMap}`, and on failure a **stored**
rejection: `400` with `details.issues`, or `409` with `OCTO_WH_409_STALE_REVISION`
(`details.currentRevision`, `details.paths`) / `OCTO_WH_409_CONFLICT` (`details.conflicts`) /
`OCTO_WH_409_IDEMPOTENCY_MISMATCH`. A replay returns the original outcome — the stored status
decides the code. `origin` is server-derived from `source.component`, never accepted in the body.

Two codes worth knowing: an architecture the caller cannot see is `404` with the **projects** code
(`OCTO_PRJ_404_ARCH_NOT_FOUND`) because the projects port resolves it; warehouse-owned resources
(change set, proposal, component) answer `OCTO_WH_404_NOT_FOUND`.

Contract: [API/data structures](../../../../docs/product_context/api-data-structure.md) and
[08 §8](../../../../docs/product_context/08-architecture-sync-contracts.md#8-api-and-event-surface).

## Events and workflows

| Event | When | Payload (target) |
| --- | --- | --- |
| `graph.patched` | Change set applied | `{revision, changeSetId, ops, changedIds}` (ids public) |
| `change_set.status` | Status change | `{changeSetId, status, validation}` |
| `conflict.detected` | Conflict found | `{changeSetId, paths, conflicts}` |
| `proposal.created` / `proposal.updated` | Proposal lifecycle | `{proposalId, changeSetId, status}` |
| `version.created` | Version frozen (emitted by versions) | `{versionId, number, revision}` |

All events are written to `core.outbox_events` in the same transaction; the relay is M-RT-01.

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

## Decisions taken (28–29 Nov 2026)

Settled while building P2; the ones that change the design are also in [PLAN.md §4](PLAN.md).

1. **Op naming (D2):** internal and API vocabulary are the same (`component.add`, `edge.add`, …).
   `layout.update` is *accepted by the schema* and rejected at the pipeline so the client reads
   "use PUT /layout", not a bare 422.
2. **Idempotency (WH3):** the change-set row is the record; the canonical hash is recomputed from
   the stored row. `core.idempotency_keys` stays for job-starting routes (N1 in the execution plan).
3. **`idMap` on replay:** the applied ops in `warehouse.revisions.ops` keep the `tempId` next to the
   resolved id, so a replay rebuilds the map without a new column.
4. **A rejected/conflicted change set is committed:** the service returns the outcome and the route
   answers with a `JSONResponse`, because raising would roll the audit row back with the request.
5. **Proposal ownership:** this module owns proposals (no separate module). Accept/reject are
   person-only: *any* API token is refused, including `personal` tokens (identity maps those to
   `ActorType.USER`, so the token id is the real signal).
6. **Graph read model:** normalized tables, read whole and traversed in memory. A JSONB snapshot
   per revision is still the likely answer if graphs grow past a few hundred nodes (P3 versions
   will tell us); the port shape does not change either way.

Still open: version transaction boundary (D4), head version pointer (D3), snapshot storage,
policy engine.

## Related

- [Change-set protocol](domain/change_set/README.md)
- [Catalog](../catalog/README.md) · [Versions](../versions/README.md) · [Layout](../layout/README.md)
- [Modules index](../README.md) · [Architecture](../../../docs/architecture.md)
- [Sync contracts](../../../../docs/product_context/08-architecture-sync-contracts.md)
- [API/data structures](../../../../docs/product_context/api-data-structure.md)
