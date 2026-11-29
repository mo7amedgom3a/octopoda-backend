# `warehouse` module — build plan (P2: M-WH-01 → M-WH-04)

**Status:** **delivered (29 Nov 2026)** — W0–W9 shipped, 99 new tests (`make test` = 413), no
migration · **Prereq:** P1 **done** (identity, catalog, projects live)
**Tickets:** M-WH-01 (10 h) → M-WH-04 (3 h) → M-WH-02 (5 h) → M-WH-03 (4 h)
**Contract:** [README](README.md) · [change-set protocol](domain/change_set/README.md) · **Phase:** P2
in [mvp-execution-plan.md](../../../../docs/backlog/mvp-execution-plan.md)

## Delivered — where the code refined this plan

Below this section is the design. These are the deltas that survived contact with the code, kept
so the next reader knows which sentence to trust.

| # | Plan said | Code does | Why |
| --- | --- | --- | --- |
| **R1** | `ensure_head` in submit *and* validate (WH2) | submit only; validate treats a missing head as revision 0 | "dry run, nothing persisted" wins |
| **R2** | claim, then validate, undoing the claim with a savepoint | validate → conflict detect → **claim** → apply (savepoint around the apply only) | validation and conflicts write nothing, so no revision is consumed; the atomic `UPDATE … WHERE revision = :base` still serialises writers |
| **R3** | `_apply` runs after an external claim | **`_apply` claims**, for submit, accept and a `theirs` fix | found by the integration suite: accept wrote rows but never moved `graph_heads.revision` |
| **R4** | `idMap` on replay | rebuilt from `revisions.ops`, which keep `tempId` next to the resolved id | no new column, and the change log stays replayable |
| **R5** | rejected change set stored, returned 400 | same, via `JSONResponse` + `errors.error_envelope` | raising would roll the audit row back with the request |
| **R6** | "tokens are machine actors" | `token_id is None` is the test: a `personal` token is still a token | identity maps `personal` to `ActorType.USER` |
| **R7** | API ops carry `targetId` etc. | public ids at the edge, UUIDs in the domain, `decode_public_ids` for port callers | `ComponentUpdate.target_id` is a `UUID` and rejects `cmp_…` |
| **R8** | provenance `/` for adds (W7) | `/` **plus** `/overrides/{key}` per authored field | a later import could otherwise overwrite `multi_az` with no conflict |
| **R9** | `KindDTO` passed to the validators | `KindSnapshot` in `domain/catalog.py`; the adapter maps | import-linter: `domain` may not import `ports` |
| **R10** | client may supply `id` on add | rejected: ids are server-assigned | an add could otherwise overwrite a live row or resurrect a deleted one |
| **R11** | cross-tenant → `OCTO_WH_404_NOT_FOUND` | architecture resolution answers the **projects** code; warehouse-owned resources use the WH code | the projects port resolves the architecture |
| **R12** | `merge` → 400 | 400, "needs a three-way patch" | matches the plan; a test pins it |
| **R13** | — | an archived architecture rejects graph writes with `OCTO_PRJ_409_ARCHIVED` | projects' rule, enforced here so warehouse is not a bypass |

Tests: **17** plan-builder, **30** validator, **23** policy/conflict unit, **20** API, **4**
authority-conflict and **5** port integration — 99 new, 413 total.


## Goal

Make the change set the **only** way the graph can change: one typed, attributable, replayable
request per user action, validated against the real catalog and applied atomically at a known
revision.

**Success criteria**

1. `POST /v1/architectures/{a}/change-sets` applies a 5-op change set (vpc → subnet → lambda,
   a root S3 bucket, one edge): revision `0 → 1`, graph rows written, `warehouse.revisions` row
   appended, `core.outbox_events` row with `graph.patched`.
2. Replay with the same `Idempotency-Key` returns the original result and no second revision;
   the same key with a different body is `409 OCTO_WH_409_IDEMPOTENCY_MISMATCH`.
3. A stale `baseRevision` is `409 OCTO_WH_409_STALE_REVISION` carrying the current revision and the
   paths that moved.
4. Any failing op applies **nothing** — no rows, no revision, no outbox event.
5. `tempId` references resolve (`idMap`), including a child whose `parentId` is a temp id.
6. `GET /v1/architectures/{a}/graph` returns the head graph, and `WarehousePort` serves the same
   data to other modules without them touching warehouse tables.
7. `make lint test` green; `make openapi` + `pnpm gen:api` clean.

## Starting point (verified)

| Thing | State |
| --- | --- |
| Tables | `warehouse.{graph_heads, components, connections, component_revisions, connection_revisions, revisions, change_sets, proposals, conflicts, provenance}` — migration `0002`, **no migration needed** |
| Unique indexes | `(architecture_id, handle) WHERE deleted_at IS NULL`, `(architecture_id, content_hash)`, `(org_id, idempotency_key)`, `(subject_id, path)`, `revisions(architecture_id, revision)` PK |
| Domain | `ops.py` (`ChangeOp` union, 11 ops), `entities.py`, `value_objects.py`, `models.py`, `mappers.py` **implemented** |
| Stubs to fill | `change_set/{envelope,pipeline,validators,conflict}.py`, `application/{services,queries,dto}.py`, `infrastructure/repositories.py`, `api/{router,schemas,dependencies}.py`, `ports/{inbound,outbound}.py`, `adapters/catalog_adapter.py` |
| Catalog | **live and complete**: 18 kinds, `kind_version`, `allowed_parents`, `companions`, `connections`, `json_schema` (`additionalProperties: false` at every level) via `CatalogPort` |
| Tenant + actor | `ArchitectureContext` (architecture + project + resolved actor) already in [`app/api/deps.py`](../../api/deps.py); projects exposes `ProjectsFacade.get_architecture_scope` |
| Idempotency | `warehouse.change_sets.idempotency_key` + unique index is enough; `core.idempotency_keys` stays unused by this module |
| Outbox | `app/core/events/models.py` (`OutboxEvent`/`OutboxEventRow`) implemented, **no relay yet** (M-RT-01) |
| JSON Schema | `jsonschema` is already a dependency |
| Graph head | `warehouse.graph_heads` is empty today; nothing creates it (P3 in projects: warehouse does) |

## Scope of this build

**In:** change-set submit + atomic apply, dry-run validation, change-set status read,
head-graph read, `WarehousePort`, provenance + field-authority conflicts + resolution,
proposals (create/list/read/accept/reject), events (`graph.patched`, `change_set.status`,
`conflict.detected`, `proposal.created|updated`).

**Out (with owner):**

| Deferred | Why / owner |
| --- | --- |
| `versions` rows, `version.create` op, restore | `versions` module (P3); the op is rejected here until then |
| `layout.update` op | `layout` owns presentation state; warehouse rejects it (I6) |
| `evidence.attach` op | `evidence` (P5); graph is not mutated by evidence |
| Policy approval (`approval_required`, `approved` status) | policy engine is not built; all P2 change sets are human/token writes with `auto_apply` semantics |
| Outbox relay / WebSocket | M-RT-01; rows are written and published later |
| Cost/findings impact in proposals | P5; fields stay `null` |
| `merge` conflict resolution | needs a three-way merge; P2 supports `mine`/`theirs` only |
| Rebase on stale base | P2 rejects stale bases; rebase lands with the import/proposal flow that needs it |
| Read models / `ui_schema` view models | P3 (M-UI-01) |

## Decisions

| # | Decision | Why |
| --- | --- | --- |
| **WH1** | **Flat, project-style routes**: `POST /v1/architectures/{a}/change-sets`, `…/change-sets/validate`, `GET /v1/change-sets/{cs}`, `POST /v1/change-sets/{cs}/resolve`, `GET /v1/architectures/{a}/graph`, `/proposals` | Matches M-WH-01's paths and the P1 convention (single resource flat, collection nested); reuses `ArchitectureContext`, so tenancy is proven once |
| **WH2** | `graph_heads` is created **here**, lazily: `INSERT … ON CONFLICT (architecture_id) DO NOTHING` with `revision = 0` at the start of both submit and validate | P3: projects never calls warehouse; first use creates the row. `ensure_head` is idempotent and race-safe |
| **WH3** | Idempotency is the **change-set row itself** (unique `(org_id, idempotency_key)`); replay compares a canonical hash of `{baseRevision, source, origin, ops}` recomputed from the stored row | No migration, no second bookkeeping table. `core.idempotency_keys` is for endpoints whose response is not a stored aggregate; a change set already is one |
| **WH4** | Replay is checked **before** the revision guard; the guard is `UPDATE graph_heads SET revision = revision + 1 … WHERE revision = :base RETURNING revision` | A replay must not answer 409; the atomic claim is what makes two concurrent submits safe |
| **WH5** | **`origin` is not accepted in the body.** It is derived from `source.component` (`dsl`→`dsl`, `canvas`→`canvas`, `agent`→`agent`, `mcp`→`mcp`, `cli`→`ci`); anything else → 422 | The actor must never be able to claim `import` through a public route (authority rules depend on it); M-WH-01's body field becomes server-derived |
| **WH6** | One transaction per submit: validate → claim revision → apply → write revisions/provenance/outbox → commit. A rejected change set is **still stored** (`status=rejected`, `validation`) and returned as `400` with `details.issues` | Audit trail without partial state; `proposed`/`validated`/`approved` statuses are reserved for proposals (M-WH-03) |
| **WH7** | Revision documents are **content-addressed over semantic fields only** (`handle, name, kind, canonical_kind, parent_id, owned_by_id, overrides, tags, ownership, source_refs, extensions, lifecycle`) — no revision numbers or timestamps | Otherwise every apply would mint a new revision id and versions could not share unchanged components |
| **WH8** | `graph_hash` = sha256 over the sorted `(id, current_revision_id)` pairs of live components + connections, stored on the head and on `revisions` | Cheap fingerprint for versions/diff and for "did anything change?" checks |
| **WH9** | JSON Pointer paths are rooted at the **component document**: `/name`, `/handle`, `/tags/team`, `/overrides/multi_az`, `/parentId`; all other roots → `400 OCTO_WH_400_INVALID_OP` | The stored document is the component; `ops.py`'s `/config/overrides/...` comment is illustrative, not a second schema |
| **WH10** | A token pinned to projects is enforced here too: architecture's `project.id` outside `actor.project_ids` → **404** | Projects enforces it on its routes; warehouse must not become the bypass |
| **WH11** | Proposals are **people-only** to accept, including admin-scoped tokens (`403`); agents may create them | Contract §"Proposals": agents propose, a human decides. Tokens are machine actors by construction |
| **WH12** | Only `mine`/`theirs` resolutions in P2; `merge` → `400` ("merge needs a three-way patch, not implemented") | Honest cut line; the `Resolution` enum already allows adding it |
| **WH13** | Soft delete = `deleted_at` + `lifecycle=deleted`; removing a component removes its edges in the same change set; a component with live children → `400 OCTO_WH_400_INVALID_PARENT` | No cascades in the database, so the service owns them; an empty container is a graph bug, not a silent delete |
| **WH14** | Authority mapping: `import` → `terraform`; `restore`/`agent`/`mcp`/`dsl`/`canvas`/`fix` → `user` (an accepted agent proposal is a human decision) | One table, in `domain/value_objects` consumers; no per-module drift |
| **WH15** | No `project_id` lookup in the HTTP path (the router has `resolved.project.id`); the **port** gets a `ProjectsPort` adapter for `propose()` only | Avoids a façade call on every submit while keeping non-HTTP callers out of the projects tables |
| **WH16** | `required_attrs` are **non-blocking warnings** in P2; JSON Schema type/`additionalProperties` violations are blocking. Blocking required-field validation arrives with the exporter, which knows the injected values | `aws_subnet` "requires" `vpc_id` and `aws_lambda_function` "requires" `function_name`/`role` — all supplied by the parent link, the handle or a companion. Demanding them in `overrides` would reject every valid authoring action |

## API

| Method | Path | Auth | Success | Notes |
| --- | --- | --- | --- | --- |
| `POST` | `/v1/architectures/{architecture}/change-sets` | engineer / `arch:write` | `200 {changeSet, revision, idMap}` | `Idempotency-Key` **required**; applies on success |
| `POST` | `/v1/architectures/{architecture}/change-sets/validate` | engineer / `arch:write` | `200 {ok, issues, currentRevision}` | dry run, nothing persisted |
| `GET` | `/v1/change-sets/{change_set}` | viewer / `arch:read` | `200 ChangeSetOut` | status, validation, applied revision, conflict paths |
| `POST` | `/v1/change-sets/{change_set}/resolve` | engineer / `arch:write` | `200 {resolution, conflicts, changeSetId?}` | `mine`/`theirs` (WH12) |
| `GET` | `/v1/architectures/{architecture}/graph` | viewer / `arch:read` | `200 {architectureId, revision, components, connections}` | head graph; lists for the canvas |
| `GET` | `/v1/architectures/{architecture}/components/{component}` | viewer / `arch:read` | `200 ComponentOut` | includes per-path provenance |
| `GET`, `POST` | `/v1/architectures/{architecture}/proposals` | viewer / engineer | `200` page · `201 {proposal, changeSet}` | `POST` validates and stores, never applies |
| `GET` | `/v1/proposals/{proposal}` | viewer / `arch:read` | `200 ProposalOut` | diff + impact + validation |
| `POST` | `/v1/proposals/{proposal}/accept` | **person** (engineer+) | `200 {proposal, changeSet, revision}` | stale base → 409 (no rebase in P2) |
| `POST` | `/v1/proposals/{proposal}/reject` | **person** (engineer+) | `200 ProposalOut` | requires `reason` |

Request body (submit):

```jsonc
{ "baseRevision": 0,
  "source": { "component": "dsl", "version": "0.3.0", "ref": "orders.octo:14" },
  "ops": [ /* ChangeOp discriminated union, 1..500 */ ] }
```

Response / error contract: `validation.issues[]` carries `{code, message, severity, blocking, path,
targetId?, fix?}`. Stable codes from the [change-set README](domain/change_set/README.md#stable-error-codes-examples),
plus `OCTO_WH_409_STALE_REVISION` (not `CONFLICT`) for a base mismatch.

## Work packages

Nine packages, **≈26 h** against the 22 h P2 estimate — the delta is the test surface plus the
API/docs/codegen tail every module pays once (P1 shipped 9 h against a 3 h ticket for the same
reason). Each package ends green.

### W1 — Envelope, codes, policy (2 h)

- `domain/change_set/codes.py` (new): the stable strings (`OCTO_WH_400_*`, `409_*`, `404_*`), no
  imports — domain stays free of `app.core`.
- `domain/change_set/envelope.py`: `ChangeSetRequest` (base revision, derived origin, source, ops),
  `ApplyOutcome` (revision, id map, changed ids, issues), `canonical_hash(payload)`.
- `application/policy.py` (new): `require_write(actor)` (role ≥ engineer **or** `arch:write`),
  `require_read`, `ensure_project_visible(actor, project_id)` (WH10), `ensure_person(actor)` (WH11).
- `application/dto.py`: `ApplyResult`, `ValidationReport`, `ChangeSetView`, `GraphView`.

### W2 — Repositories (3 h)

`infrastructure/repositories.py` + Protocols in `domain/repositories.py`:

- `GraphRepository`: `ensure_head`, `head_revision`, `claim_revision`, `load_live_graph`,
  `get_component`, `get_connection`, `save_component`, `save_connection`, `soft_delete_*`,
  `store_component_revision` / `store_connection_revision` (`ON CONFLICT DO NOTHING` then select by
  content hash), `append_revision_entry`, `write_outbox`, `changed_subject_ids(base, head)`.
- `ChangeSetRepository`: `get`, `get_by_key`, `insert`, `mark_applied`, `mark_rejected`,
  `mark_conflicted`, `superseded_by`.
- `ProvenanceRepository`: `get(subject_id, path)`, `upsert`, `list_for_subject`.
- `ProposalRepository` + `ConflictRepository`: insert/list/get/status updates.

All reads filter by `org_id`; keyset pagination reuses `app/shared/pagination.py`.

### W3 — Plan builder + apply engine (4 h)

- `domain/change_set/pipeline.py`: pure `build_plan(ops, live_graph)` — assigns ids (UUIDv7),
  resolves `tempId` (two passes: add first, then references), applies ops in a stable order
  (adds → updates → reparents → removes → edges) to an in-memory graph, returns
  `Plan {components, connections, changed_ids, id_map, removed_edge_ids}`.
- `application/services.py`: `ChangeSetService.submit(actor, scope, request, idempotency_key)`,
  `validate(actor, scope, request)` and `get(actor, change_set)`; orchestration only (order below),
  no SQL.
- Apply steps inside the one transaction: claim revision → plan → persist components/connections
  (`created_revision`/`updated_revision`) → content-addressed revision rows → `revisions` entry →
  `graph_heads` (revision, graph_hash, last_change_set_id) → change set `applied` → outbox.

### W4 — Validators + catalog adapter (3 h)

- `adapters/catalog_adapter.py`: `CatalogKindLookup` over `CatalogPort.get_kind` (cached per
  request, one call per distinct kind).
- `domain/change_set/validators.py` (pure, takes `{type_key: KindDTO}`):
  kind exists · `handle` shape/duplicates · parent allowed by `allowed_parents` (empty ⇒ root) ·
  no containment cycle · edge endpoints live in the architecture · intent allowed by the source
  kind's `connections` (direction `outbound`, intent match) · `actions ⊆` allowed actions ·
  companions only if the catalog declares them · `layout.update` / `version.create` /
  `evidence.attach` / `proposal.resolve` rejected with a message naming the owning phase.
- Validate `overrides` with `jsonschema.Draft202012Validator(kind.json_schema)`; map errors to
  issues with JSON Pointer paths (blocking). `required_attrs` become **warnings** (WH16).

### W5 — API surface (3 h)

- `api/schemas.py`: `ChangeSetIn`, `SourceIn`, `ChangeSetOut`, `ValidationIssueOut`,
  `ApplyResultOut`, `GraphOut`, `ComponentOut`, `ProposalIn/Out`, `ResolveIn`, `RejectIn`.
- `api/router.py`: submit, validate, get (resolve/proposals in W7/W8).
- `app/api/deps.py`: `get_warehouse_service`, `WarehouseServiceDep`, `get_change_set_context`
  (decode `cs_` → load → resolve org through identity → 404 `OCTO_WH_404_NOT_FOUND`).

### W6 — `WarehousePort` + graph read (3 h) · **M-WH-04**

- `ports/inbound.py`: `WarehousePort` Protocol + `GraphDTO` (nodes/edges **keyed by public id**),
  `ComponentDTO`, `EdgeDTO`, `ValidationResultDTO`, `ProposalRef`.
- `application/queries.py`: `WarehouseQueries` implementing the port — `get_graph`,
  `get_component`, `query_components`, `validate`, `blast_radius` (descendants by `parent_id` +
  companions by `owned_by_id` + inbound dependents, transitive, deduped), `propose` stub raising
  `NotImplementedError` until W8 wires it.
- `GET /v1/architectures/{a}/graph` + `GET …/components/{c}`; deps adds `get_warehouse_port`.

### W7 — Provenance + conflicts (3 h) · **M-WH-02**

- `domain/change_set/conflict.py`: `detect(plan, provenance)` → field-authority conflicts (W14
  authority, `user` path vs `terraform` change), both sides with `ConflictSide`.
- Apply writes one provenance row per changed path (`/` for adds/removes, the op path for updates,
  `/parentId` for reparents).
- `resolve(actor, change_set, resolution, reason)`: `mine` → conflicts resolved, change set
  superseded, nothing applied; `theirs` → conflicts resolved, a new `fix` change set applies the
  same ops at the current head; both return the updated conflicts.

### W8 — Proposals (4 h) · **M-WH-03**

- `propose`: validate only → change set `validated` + proposal (`diff`, `impact.blast_radius`);
  invalid → `400`, nothing stored.
- `accept`: person-only, re-validate at head, apply through the same engine, proposal `accepted`.
- `reject`: reason required, proposal/change set rejected; both write outbox events.
- `ports/outbound.py` `ProjectsPort` + `adapters/projects_adapter.py` over `ProjectsFacade`;
  deps adds `get_projects_facade` (three lines). Only `propose()` needs it (WH15).
- Routes: list/get/accept/reject.

### W9 — Docs, OpenAPI, frontend (1 h)

Warehouse README status + folder map + API table; `app/modules/README.md` §9 (flat warehouse
routes); backend README "API today"; `docs/running.md` change-set curl; execution plan P2 boxes;
`make openapi` → `OPENAPI_URL=../octopoda-backend/openapi.json pnpm gen:api` → `pnpm typecheck`.

## Order of operations inside `submit` (the contract, made concrete)

```
1. schema            FastAPI + Pydantic                        → 422 OCTO_WH_422_SCHEMA
2. authz             policy.require_write + project allow-list → 403 / 404
3. replay            get_by_key → canonical hash compare       → 200 (same) / 409 mismatch
4. ensure_head       INSERT … ON CONFLICT DO NOTHING            (revision 0)
5. claim_revision    UPDATE … WHERE revision = :base RETURNING  → 0 rows = 409 STALE_REVISION
6. catalog+graph     validators (pure) over the plan            → 400 + issues
7. provenance        upsert rows for changed paths
8. apply             components/connections/revisions/change log/head/outbox
9. commit            by get_write_session
```

A blocking issue at 6 or a conflict at 7 rolls back 5, so the revision is not consumed.

## Tests (≈40 new)

**Unit** — plan builder: temp ids (parent by `tempId`), ordering (add → update → remove), idMap;
canonical hash stability across JSONB round-trip; validators: unknown kind, root parent, cycle,
duplicate handle, bad intent, `layout.update` rejected, remove-with-children; policy matrix
(engineer/viewer, `arch:write`, pinned token); conflict detection (user path vs import).

**Integration** (`tests/integration/test_warehouse_api.py`, self-purging like the projects suite):

| Case | Expected |
| --- | --- |
| 3-op apply on a fresh architecture | 200, revision 1, rows + `revisions` + `graph.patched` in outbox, `idMap` resolves |
| replay same key | same body, revision stays 1, outbox count unchanged |
| same key, different body | 409 `OCTO_WH_409_IDEMPOTENCY_MISMATCH` |
| stale base (0 after 0→1) | 409 `OCTO_WH_409_STALE_REVISION` with `currentRevision` |
| failing op (lambda inside S3) | 400 `OCTO_WH_400_INVALID_PARENT`, revision unchanged, no rows |
| unknown kind | 400 `OCTO_WH_400_INVALID_KIND` |
| `layout.update` | 400 with a message naming `layout` |
| component.update path not supported | 400 `OCTO_WH_400_INVALID_OP` |
| remove a component with edges | edges soft-deleted in the same revision |
| two submits at the same base, concurrent | exactly one 200, one 409 |
| cross-tenant architecture + malformed `arc_` | 404 `OCTO_WH_404_NOT_FOUND` |
| graph read after apply | head revision + live components only |
| port blast radius (VPC) | every subnet and everything inside it |
| `user` `multi_az` then an `import` update | 409 `OCTO_WH_409_CONFLICT`, both sides returned (the import side calls the service directly — the public route cannot claim `import`, WH5) |
| resolve `theirs` | applies, conflict resolved, new change set id returned |
| agent token proposes | 201, status `validated`, nothing applied |
| agent token accepts | 403 `OCTO_WH_403_FORBIDDEN` |
| person accepts | applied, proposal `accepted`, revision moves |
| reject with reason | proposal `rejected`, change set `rejected` |

## Edge cases and how each is settled

- **Two concurrent applies** → the atomic claim is the serialization point; the loser gets 409, not
  a lost update. Test with two sessions.
- **Replay after a rejection** → the stored change set is returned as-is (same status/validation);
  a fix must use a new key.
- **`tempId` collisions** → 400 `OCTO_WH_400_INVALID_OP` (duplicate within the change set).
- **Handle renamed to an existing handle** → 400 before SQL; the partial unique index is the
  backstop (IntegrityError mapped to `OCTO_WH_409_CONFLICT`).
- **Re-adding a soft-deleted handle** → allowed (index is `WHERE deleted_at IS NULL`).
- **Empty ops** → 422 for both submit and validate (`min_length=1`).
- **Huge change sets** → `max_length=500` ops, 422 beyond.
- **`version.create` in P2** → 400 "versions lands in P3"; the graph revision is not bumped, so no
  version can be orphaned.
- **Trailing state** if the client dies mid-request → the transaction rolls back; nothing to clean.

## Verification

```bash
cd octopoda-backend
make lint && make test                     # 314 → ~354 passed

RESP=$(curl -s -X POST localhost:8000/v1/auth/dev-token -H 'Content-Type: application/json' -d '{}')
TOKEN=$(echo "$RESP" | jq -r .accessToken); ORG=$(echo "$RESP" | jq -r .organization.slug)
PRJ=$(curl -s -X POST "localhost:8000/v1/orgs/$ORG/projects" -H "Authorization: Bearer $TOKEN" \
  -d '{"name":"Warehouse demo"}' -H 'Content-Type: application/json' | jq -r .id)
ARC=$(curl -s -X POST "localhost:8000/v1/projects/$PRJ/architectures" -H "Authorization: Bearer $TOKEN" \
  -d '{"name":"orders-api"}' -H 'Content-Type: application/json' | jq -r .id)

curl -s -X POST "localhost:8000/v1/architectures/$ARC/change-sets" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" -d '{"baseRevision":0,"source":{"component":"dsl"},"ops":[
    {"op":"component.add","component":{"tempId":"vpc","handle":"orders-vpc","kind":"aws_vpc",
      "overrides":{"cidr_block":"10.0.0.0/16"}}},
    {"op":"component.add","component":{"tempId":"subnet","handle":"orders-private-a","kind":"aws_subnet",
      "parentId":"vpc","overrides":{"cidr_block":"10.0.1.0/24","availability_zone":"me-central-1a"}}},
    {"op":"component.add","component":{"tempId":"api","handle":"orders-api","kind":"aws_lambda_function",
      "parentId":"subnet"}},
    {"op":"component.add","component":{"tempId":"bucket","handle":"invoices","kind":"aws_s3_bucket"}},
    {"op":"edge.add","edge":{"from_id":"api","to_id":"bucket","intent":"writes_to"}}]}' | jq

psql -c "select revision, graph_hash from warehouse.graph_heads where architecture_id='…'"   # 1, sha256
psql -c "select event_type, revision from core.outbox_events order by occurred_at desc limit 1"
```

## Hand-off

- **`versions` (P3):** read `graph_heads.revision` as `seq`, and build the manifest from
  `components.current_revision_id` at that revision. `version.create` becomes legal here; until
  then it is rejected.
- **`layout` (P3):** sends its own `layout.changed` event; never a graph revision.
- **`ui_schema` (P3):** consume `GET /v1/architectures/{a}/graph` or `WarehousePort.get_graph`.
- **Adel (agents/MCP):** `get_warehouse_port` is the switch — no fakes needed; `propose()` lands in
  W8, `blast_radius` in W6.
- **P4 import:** creates proposals with `source.component="terraform-import"`; the port's `propose`
  is the only entry it needs.
