# Backend architecture

> **Scope.** This document explains how the backend is structured, how a request and a change
> travel through it, how modules collaborate, where data lives, and which rules must hold. It
> describes the **target architecture** and marks what is actually implemented today.
>
> **Status (27 Nov 2026):** application shell, dependency wiring, module registry and
> architecture tests exist. The **data layer is implemented** (73 tables in 13 module schemas,
> entities, ORM rows, mappers, migration `0002`; see [data-model.md](data-model.md)). Domain
> logic, repositories, use cases and routes are scaffolds. See
> [§14](#14-implemented-vs-target) before relying on any flow here.
>
> **Visual companion:** [backend architecture design](../../docs/backend-architecture-design.md)
> and [draw.io diagram](../../docs/octopoda-backend-architecture.drawio).

## 1. Goals and non-goals

### Goals

1. Make the canonical architecture graph the **only source of truth** for every view.
2. Let humans (canvas, DSL, import) and agents produce **the same typed change sets**.
3. Keep every semantic change **atomic, attributable, replayable and immutable as history**.
4. Keep presentation (layout) and evidence separate from meaning.
5. Make sync freshness and failures **visible** instead of silently degrading.
6. Never hold customer cloud credentials and never apply changes to a cloud account.
7. Stay a **modular monolith** until scale or team boundaries justify extraction.

### Non-goals (MVP)

- Running Terraform applies, drift remediation or cloud discovery.
- Multi-cloud/Kubernetes translation and a marketplace.
- Realtime multiplayer/CRDT editing.
- Billing automation, SSO/SCIM, compliance certification.
- A generic workflow builder; Temporal workflows are product-specific.

## 2. System context

```mermaid
flowchart TB
    Architect([Architect / platform engineer])
    Agent([External agent:<br/>Claude Code, Cursor, CLI])
    CI([Customer GitHub repo<br/>+ Action / webhook])

    subgraph Octopoda
        Studio[Studio web app]
        API[Backend API]
        Worker[Backend worker]
        MCP[MCP endpoint]
        DB[(PostgreSQL)]
        Cache[(Redis)]
        Temporal[(Temporal)]
        Objects[(S3 artifacts)]
        Sandbox[Sandbox jobs]
    end

    GitHub[GitHub API]
    LLM[OpenAI / Bedrock]
    Scanners[tofu, checkov, trivy,<br/>tflint, opa]

    Architect --> Studio --> API
    Agent --> MCP --> API
    CI -- "plan.json, webhooks" --> API
    API --> DB
    API --> Cache
    API --> Temporal
    API --> Objects
    API --> LLM
    Worker --> Temporal
    Worker --> DB
    Worker --> Objects
    Worker --> Sandbox --> Scanners
    API --> GitHub
    Worker --> GitHub

    Cloud[(Customer cloud account)]
    CI -. "runs in customer CI;<br/>no credentials here" .-> Cloud
```

**Trust boundary.** The control plane never receives cloud credentials. Repo access is scoped
and customer-side (GitHub App or CI action). Any operation that needs the cloud runs in the
customer's CI or a self-hosted runner, not in Octopoda's API or worker.

## 3. Runtime topology

| Process | Technology | Started by | Responsibilities |
| --- | --- | --- | --- |
| API | Uvicorn + FastAPI | `uvicorn app.main:app` | HTTP, WebSocket, MCP transport, auth, validation, reads, starts workflows |
| Worker | Temporal worker | `python -m app.worker.main` | Workflows/activities: imports, exports, scans, sync, agent runs |
| PostgreSQL | 17 + pgvector | Compose / managed service | Transactional state, graph revisions, change log, evidence, audit; vector search when needed |
| Redis | 8 | Compose / managed service | Cache, pub-sub, short-lived state; never source of truth |
| Temporal | 1.32 | Compose / managed service | Durable execution, retries, timers, long-running jobs |
| Object storage | S3 / LocalStack | Compose / AWS | Immutable graph snapshots, run/export artifacts |
| Sandbox | Docker now, gVisor later | Worker/temporal activity | Runs Terraform/OpenTofu, scanners and cost with no cloud creds |

### API startup and shutdown

`app/main.py` builds the app and registers a lifespan:

```
create_app(settings)
  ├─ configure_logging()
  ├─ FastAPI(title="Octopoda API", version="0.1.0")
  ├─ CORS middleware
  ├─ register_exception_handlers()
  ├─ GET /health, GET /ready
  └─ build_api_router(settings.api_prefix)
        └─ load_modules()                    # import 15 module.py files (cached)
              └─ include each ModuleSpec.router under /v1

lifespan startup
  ├─ init_engine(settings)                   # async SQLAlchemy engine + session factory
  ├─ init_redis(settings)
  └─ connect_temporal(settings)              # best effort: API stays up if Temporal is down
lifespan shutdown
  ├─ close_redis()
  └─ dispose_engine()
```

Module imports must stay cheap: no network, DB or file I/O at import time. Expensive clients
are initialized in the lifespan or lazily on first use.

## 4. Code architecture

### 4.1 Modular monolith + ports and adapters

Each bounded context follows the same layers:

```
module.py                 composition root: ModuleSpec(router, workflows, activities)
api/                      HTTP schemas, dependencies, router
application/              use cases: commands, queries, DTOs, services
  (optional subfolders)   normalizers/, form_schema/, exporter/, etc.
domain/                   entities, value objects, events, exceptions, repository ports
ports/                    inbound facade (public) + outbound Protocols (needed capabilities)
infrastructure/           SQLAlchemy models, mappers, repositories, external clients
adapters/                 implement outbound ports by calling other modules' inbound ports
workflows/                Temporal workflows (deterministic) + activities (side effects)
```

Dependency direction (enforced by `import-linter`):

```
module
  └── api | workflows
        └── infrastructure | adapters
              └── application
                    └── ports
                          └── domain
```

Rules:

- `domain` imports **nothing** from FastAPI, SQLAlchemy, Temporal, LangGraph, OpenAI, Redis,
  boto3 or `app.core`. It contains rules and Protocol definitions only.
- `application` orchestrates domain objects and ports; no HTTP, ORM or workflow decorators.
- `infrastructure` is the only place with SQLAlchemy models and external SDK calls.
- `adapters` is the only place allowed to call **another module's** `ports/inbound.py`.
- `module.py` may import everything in its own module to wire it. It must not become a second
  application layer.
- No module imports another module's `domain`, `application`, `infrastructure` or repositories.

Full rationale and examples: [`../app/modules/README.md`](../app/modules/README.md).

### 4.2 Shared kernel

`app/core/` contains infrastructure shared by all modules: settings, logging, errors, IDs,
module registry, DB session/engine, Redis, Temporal, events, realtime, storage, LLM clients and
security. It must not import `app.modules.*`.

`app/shared/` contains tiny base primitives (entity, value object, result, pagination). It also
must not import modules. Neither is a place for business rules.

### 4.3 Module registry

The registry is a tuple, not dynamic discovery. Every new module must be added in **three**
places:

1. `app/core/module_registry.py` — `MODULE_NAMES`.
2. `pyproject.toml` — both import-linter contracts (`modules` and `containers` lists).
3. `app/modules/<name>/module.py` — exports `MODULE = ModuleSpec(...)`.

The registry is cached (`functools.cache`), so module import errors fail first at startup/test
collection, which is intentional.

### 4.4 Request lifecycle

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant API as FastAPI (/v1)
    participant R as Module router
    participant D as api/dependencies.py
    participant S as Application service
    participant Dom as Domain
    participant P as Outbound port
    participant Infra as Infrastructure / adapter

    C->>API: HTTP request + bearer/token
    API->>R: route match
    R->>D: session, actor, scope, idempotency
    D-->>R: ActorContext / AsyncSession
    R->>S: command or query (Pydantic → DTO)
    S->>Dom: enforce invariants
    S->>P: repository / other-module facade
    P->>Infra: SQL / S3 / Temporal / inbound port
    Infra-->>S: domain objects / DTOs
    S-->>R: result DTO
    R-->>C: response schema (camelCase) + error envelope on failure
```

Error mapping:

- `OctopodaError` → stable `{ "error": { code, message, paths, retryable, details } }`.
- `RequestValidationError` → `422` with `OCTO_VALIDATION_FAILED`.
- Unknown exceptions → 500, logged with a request ID; never leak internals.

Cross-cutting HTTP code lives in [`../app/api/README.md`](../app/api/README.md).

## 5. Module dependencies

The dependency graph below is the **design target**. Today only the scaffolding exists, and
module READMEs list the same relationships. Arrows mean “consumer → provider through an
adapter”; no arrow means no direct dependency.

```mermaid
flowchart TD
    identity[identity]
    catalog[catalog]
    audit[audit]
    projects[projects]
    versions[versions]
    warehouse[warehouse]
    layout[layout]
    dsl[dsl]
    terraform[terraform]
    evidence[evidence]
    cost[cost]
    sync[sync]
    git[git_integration]
    agents[agents]
    mcp[mcp]
    ui[ui_schema]

    projects --> identity
    versions --> projects
    warehouse --> catalog
    warehouse --> projects
    warehouse --> versions
    layout --> projects
    layout --> warehouse
    dsl --> catalog
    dsl --> warehouse
    terraform --> catalog
    terraform --> projects
    terraform --> warehouse
    terraform --> versions
    terraform --> sync
    cost --> warehouse
    evidence --> cost
    evidence --> catalog
    evidence --> warehouse
    evidence --> versions
    evidence --> terraform
    evidence --> sync
    git --> projects
    git --> terraform
    git --> warehouse
    git --> versions
    git --> evidence
    git --> sync
    sync --> projects
    agents --> catalog
    agents --> projects
    agents --> warehouse
    agents --> dsl
    agents --> versions
    agents --> evidence
    mcp --> catalog
    mcp --> projects
    mcp --> warehouse
    mcp --> versions
    mcp --> evidence
    mcp --> sync
    ui --> catalog
    ui --> projects
    ui --> warehouse
    ui --> layout
```

Foundations (`identity`, `catalog`, `audit`) are consumed by nearly every module for actor
context, kind rules and audit append; those edges are omitted for readability. `identity` and
`catalog` do not depend on any business module. `audit` accepts events and depends on none.

**Cycle prevention.** If two modules need each other, one direction must become an event or a
read model:

- `warehouse → versions` creates the immutable snapshot. `versions` never writes the graph and
  never calls `warehouse`. Restore is orchestrated by `warehouse` using a version snapshot.
- `sync` is a **read model/registry**, not an orchestrator. Adapters (`terraform`, `evidence`,
  `git_integration`) report health to `sync`; `sync` does not call them back.
- `mcp` and `agents` both use the same module facades. Neither calls the other; `mcp` is an
  external transport, not the agent implementation.

### 5.1 Synchronous collaboration

Use a synchronous call only when the caller cannot complete its use case without the answer
and both modules share the same transaction boundary:

```
warehouse application service
  → warehouse.ports.outbound.CatalogPort (Protocol)
  → warehouse.adapters.catalog_adapter.CatalogAdapter
  → catalog.ports.inbound.CatalogFacade (Protocol)
```

The adapter is the **only** legal crossing. The provider exposes stable DTOs in
`ports/inbound.py`; it never exposes ORM rows or domain entities.

### 5.2 Asynchronous collaboration

Use Temporal or the outbox when work is long, retryable or must not block the request:

- Import/export, scans, model runs, GitHub sync, agent runs → Temporal workflows.
- Graph/version/evidence notifications → domain events + transactional outbox → WebSocket
  fan-out and audit consumers.
- Never use `asyncio.create_task` for durable work. It dies with the process and has no retry
  or visibility.

### 5.3 Cross-module flow: authoring to version

```mermaid
sequenceDiagram
    autonumber
    participant U as User / DSL / Canvas
    participant API as API
    participant DSL as dsl (optional)
    participant WH as warehouse
    participant CAT as catalog
    participant VER as versions
    participant DB as PostgreSQL
    participant WS as WebSocket

    U->>DSL: parse .octo text (optional)
    DSL->>CAT: validate kinds/defaults/parents
    DSL-->>U: ops + diagnostics
    U->>API: POST /architectures/{a}/changesets<br/>baseRevision, ops, Idempotency-Key
    API->>WH: submit change set
    WH->>CAT: validate op payloads, containment, edges
    WH->>WH: revision + field-authority conflict check
    WH->>DB: BEGIN; apply ops; revision+1; change log; outbox
    WH->>VER: create immutable version (snapshot + hash)
    VER-->>WH: version DTO
    WH->>DB: COMMIT
    WH->>WS: graph.patched / version.created
    API-->>U: 201 { changeSet, version }
```

The transaction boundary between graph apply and version creation is a deliberate design
decision; see [§15 D4](#15-decisions-to-record-as-adrs). Either both commit or the request
fails — a graph revision must never exist without its declared version when a version was
requested.

### 5.4 Cross-module flow: GitHub import

```mermaid
sequenceDiagram
    autonumber
    participant GH as GitHub / Action
    participant GIT as git_integration
    participant SYN as sync
    participant TF as terraform
    participant WH as warehouse
    participant EV as evidence
    participant VER as versions

    GH->>GIT: signed webhook / plan.json upload (idempotency key)
    GIT->>GIT: verify HMAC + timestamp, dedupe delivery
    GIT->>SYN: record attempt / adapter status
    GIT->>TF: start import workflow (repo, commit, root)
    TF->>TF: sanitize secrets/account IDs
    TF->>TF: parse plan → components/edges, unknown → generic
    TF->>WH: propose change set (never direct apply)
    WH-->>TF: proposal + validation + diff
    TF->>EV: run model scan (optional, async)
    EV-->>GIT: findings/cost deltas
    GIT->>GH: PR comment (diff, cost, findings, sync status)
    GIT->>SYN: record success/lag/coverage
    GH->>GIT: merge to main
    GIT->>VER: create version linked to commit SHA (after accepted change set)
```

The exact order of scan vs. proposal is adjustable, but the invariants are not: import is a
**proposal**, the raw payload is sanitized before storage/LLM use, unknown resources become
`generic` and are never dropped, and `git_integration` never pushes to the main branch.

### 5.5 Cross-module flow: evidence

```
Temporal ModelRunWorkflow
  → terraform export (render HCL for the version)
  → sandbox activity (tofu init/validate/plan, checkov, trivy, tflint, opa)
  → cost estimate (cost port: in-house engine, no external pricing tools)
  → evidence normalizers (tool output → stable evidence records)
  → target mapping (component/edge IDs; unmapped → architecture-level)
  → append-only evidence rows + artifacts in S3
  → severity/cost aggregates → WebSocket + version evidence summary
  → one-click fix → warehouse proposal (never direct mutation)
```

Evidence is **append-only**. A newer run supersedes the display, never the history. Deleted
components leave orphaned evidence retained for audit.

## 6. Data architecture

### 6.1 Ownership

Each module owns one Postgres schema. Full design: [data-model.md](data-model.md); columns:
[data-model-reference.md](data-model-reference.md).

| Module | Schema | Tables | Notes |
| --- | --- | --- | --- |
| `identity` | `identity` | `organizations`, `users`, `memberships`, `invitations`, `api_tokens`, `entitlements` | Tenant boundary; tokens stored hashed |
| `projects` | `projects` | `projects`, `architectures`, `architecture_targets` | Metadata only; no head pointer (D3) |
| `catalog` | `catalog` | 22 global tables (canonical taxonomy, providers, resource types/schemas, mappings, rules, prices, policy rules) | Global, read-mostly; seeded from YAML (D5) |
| `warehouse` | `warehouse` | `graph_heads`, `components`, `connections`, `component_revisions`, `connection_revisions`, `provenance`, `revisions`, `change_sets`, `proposals`, `conflicts` | Hybrid: live head + content-addressed revisions |
| `layout` | `layout` | `layouts` | LWW, separate revision |
| `versions` | `versions` | `versions`, `version_evidence`, `share_links` | Immutable; manifest → revisions; snapshot in S3 |
| `dsl` | — | none | Pure parse/print |
| `terraform` | `terraform` | `import_jobs`, `export_jobs`, `file_ownership` | Artifacts in S3; change sets via warehouse |
| `evidence` | `evidence` | `runs`, `run_steps`, `evidence`, `evidence_targets`, `findings`, `finding_waivers`, `cost_estimates`, `cost_lines` | Append-only |
| `cost` | `cost` | `skus`, `price_sources` | Global (no `org_id`); seeded from rate cards |
| `sync` | `sync` | `adapter_manifests`, `adapter_states`, `sync_attempts`, `quarantine_items` | Registry + read model |
| `git_integration` | `git` | `repositories`, `webhook_deliveries`, `ci_syncs`, `pull_requests`, `pr_comments` | Idempotent deliveries |
| `agents` | `agents` | `sessions`, `messages`, `runs`, `tool_calls`, `knowledge_chunks` | pgvector HNSW; LangGraph checkpoints in same schema (library-managed) |
| `mcp` | — | none | Tool calls recorded in `agents.tool_calls` + audit |
| `ui_schema` | — | none | Read models from graph + catalog + layout |
| `audit` | `audit` | `events` | Append-only |
| shared kernel | `core` | `outbox_events`, `idempotency_keys` | Transactional outbox; HTTP idempotency |

### 6.2 Storage rules

- **Data only in the database:** PKs and indexes; no foreign keys, CHECK constraints, triggers,
  functions, RLS or server defaults. UNIQUE indexes only where concurrency needs them
  (idempotency, live handles, content hashes). The backend enforces every rule; guard tests in
  `tests/architecture/test_db_rules.py` keep it that way.
- **PostgreSQL:** identity, relationships and anything queried/joined as columns; configs,
  graph snapshots and schemas as JSONB validated by Pydantic/JSON Schema. The local image ships
  pgvector (`0001_enable_pgvector`) for embeddings/semantic retrieval when the agent needs it.
- **Graph shape:** nodes and edges are maps keyed by stable IDs; IDs never change on rename;
  human `handle` may change. Layout coordinates never enter the graph.
- **Immutability:** versions, evidence and audit rows are append-only. Corrections are new
  records or new versions, not edits.
- **Snapshots:** version graph JSON is written to S3 with a content hash; the database stores
  the pointer, hash and metadata. Readers verify the hash.
- **Tenancy:** every tenant table carries `org_id` (and `project_id`/`architecture_id` where
  applicable); every query is scoped. Cross-tenant access returns 404, not 403.
- **No cross-module SQL:** modules query their own tables. Joins across contexts happen in a
  read model or through inbound ports.
- **Migrations:** one Alembic chain. Models are imported in `migrations/env.py`; every module
  contributes to `Base.metadata`. See [`../migrations/README.md`](../migrations/README.md).
- **Deletion:** soft delete for components/projects; hard delete only by retention policy.
  Evidence and audit survive the subject.

### 6.3 Catalog storage

The `catalog` schema (22 tables, data-layer.md design) exists. A seed loader fills it from the
YAML definitions under `app/modules/catalog/definitions/aws/` (D5). The `CatalogPort` hides
the source, so consumers do not change.

## 7. Events and realtime

### Domain events and outbox

The target is a **transactional outbox**: the change set apply writes the new graph state, the
change log and an outbox row in one transaction. A relay publishes events after commit.

Event envelope (planned, from the product contract):

```json
{
  "id": "evt_...",
  "type": "graph.patched",
  "ts": "2026-11-27T12:00:00Z",
  "architectureId": "arc_...",
  "revision": 42,
  "payload": { "revision": 42, "ops": [], "changedIds": [] }
}
```

Initial event types: `graph.patched`, `change_set.status`, `conflict.detected`,
`version.created`, `evidence.attached`, `sync.status`, `job.progress`, `agent.stream`,
`layout.changed`.

### WebSocket

One socket per client session, channels scoped by org/architecture/run/proof/agent. The socket
is **server-push only** (subscriptions and presence are the only client messages). Clients
write through REST. The target protocol uses short-lived tickets, per-channel sequence
numbers, replay of the last 15 minutes and `resync.required` when the gap is older
(see [`api-data-structure.md`](../../docs/product_context/api-data-structure.md)).

Current code: `app/core/realtime/gateway.py` and `ws_manager.py` are stubs; no socket endpoint
is mounted.

### Why not an external bus in the MVP

The MVP runs one Postgres and one API/worker deployment. The outbox + WebSocket is simpler and
transactionally consistent. Redis pub/sub may fan out across API instances when more than one
instance runs, but it is not the source of truth. Kafka/SNS is a later scale decision.

## 8. Async workflows (Temporal)

- One task queue: `TEMPORAL_TASK_QUEUE` (default `octopoda-main`).
- `app/worker/main.py` connects and runs a worker built by `app/core/temporal/worker.py`.
- Workflows and activities are contributed by each module's `ModuleSpec`; the registry core
  also adds `SystemPingWorkflow` / `ping_activity` to verify the worker.
- **Workflows must be deterministic:** no network, DB, random, clock or file I/O. All side
  effects go in activities.
- **Activities are idempotent** where possible and take explicit ids; retries are configured
  per activity.
- Long jobs return a job/run resource from the API (`202`) and stream progress; the workflow
  ID is the job/run ID to make retries and lookups stable.
- The worker can scale independently of the API. It must be deployable from the same image
  (`python -m app.worker.main`).

Planned workflows by module: `terraform` import/export, `evidence` model runs/scans,
`git_integration` webhook/PR, `sync` reconciliation, `agents` agent runs. Today only the system
ping workflow exists.

## 9. Security, tenancy and trust boundaries

| Control | Rule |
| --- | --- |
| **Server-only writer** | Only the warehouse applies semantic changes; clients/adapters submit change sets |
| **Zero cloud credentials** | No field, env var or API accepts AWS/GCP/Azure keys; no AWS SDK calls in control-plane code |
| **No apply** | No `terraform apply`, cloud write API or agent apply tool; proposals only |
| **Authentication** | Cognito JWT for people (target), hashed project/API tokens for machines; transport independent |
| **Authorization** | Roles `owner`/`admin`/`engineer`/`viewer` + token scopes; enforced server-side; UI hiding is not security |
| **Tenant isolation** | Every query scoped by org/project; cross-tenant returns 404; automated isolation tests |
| **Webhooks** | HMAC-SHA256, timestamp < 5 min, idempotency key, replay rejection, payload limit |
| **Data sanitization** | `plan.json` secrets/account IDs redacted before storage or LLM calls |
| **Artifacts** | Private S3 objects; short-lived signed URLs; no public buckets |
| **Audit** | Append-only record of auth, change sets, approvals, exports, adapter events, admin actions |
| **Retention** | Configurable; default 12 months; soft delete then purge by policy |
| **Rate limits** | Per token and org; `429` + `Retry-After`; payload size caps |

**Trust boundary:** the browser, external agents, GitHub payloads and scanner outputs are all
**untrusted**. Validate at the edge and again in the domain; never execute tool output as code;
never trust a client-supplied actor, tenant, version or field authority.

## 10. Reliability and observability

### Health and readiness

- `GET /health` → liveness, always `{ "status": "ok" }` if the process is up.
- `GET /ready` → checks Postgres (`SELECT 1`), Redis (`PING`) and Temporal health; returns
  `503` with a per-dependency breakdown if any fails.
- Docker healthchecks use `/health`; the deployment readiness probe should use `/ready`.
- Temporal connection failure at boot is logged and tolerated; the API remains up and
  `/ready` reports the dependency as down. This avoids a crash loop while Temporal recovers,
  but orchestration-dependent endpoints must fail closed.

### Logging

- structlog with context vars; JSON in deployed environments (`LOG_JSON=true`), pretty console
  locally.
- Include request ID, org/project/architecture, change-set ID, workflow/run ID and adapter
  name on relevant logs.
- Never log tokens, secrets, raw `plan.json` values or customer identifiers beyond what is
  needed for support.

### Metrics and SLOs (planned)

From the sync contract: change-set apply p95 ≤ 500 ms, graph patch delivery p95 ≤ 1 s, Git
push → version p95 ≤ 2 min, adapter sync success ≥ 99%, sync freshness ≤ 60 s, cross-tenant
isolation tests 100% pass. Suggested metrics:

```
octopoda_sync_attempts_total{component,status}
octopoda_sync_lag_seconds{component}
octopoda_sync_coverage_ratio{component}
octopoda_conflicts_total{component,type}
octopoda_changeset_apply_duration_ms{result}
octopoda_ws_delivery_duration_ms
octopoda_quarantine_depth{component}
octopoda_import_generic_ratio
```

### Failure policy

| Failure | Behaviour |
| --- | --- |
| Transient adapter/network error | Retry with exponential backoff; after max attempts quarantine and alert |
| Rate limit / 429 | Back off, mark lag, do not fail the architecture |
| Schema mismatch / invalid signature | Quarantine; keep last data; adapter degraded; replay after fix |
| Unauthorized / malformed | 4xx, no retry, stable code |
| Partial import / unknown kind | Import the rest; preserve unknown as `generic`; report coverage |
| Conflicting edit | `409` with paths and both sides; never silently overwrite |
| Deleted component with evidence | Soft delete; evidence orphaned but retained |
| Stuck workflow | Temporal timeout/retry; dead-letter; visible job failure |

## 11. Warehouse invariants

These are non-negotiable and should appear in tests:

| ID | Invariant |
| --- | --- |
| **I1** | One canonical graph per architecture; every other view is a projection |
| **I2** | The server is the only writer; clients/adapters submit change sets |
| **I3** | Every semantic change is a typed change set with base revision, actor, source and idempotency key |
| **I4** | Optimistic concurrency: apply only against the revision it was based on, or rebase explicitly |
| **I5** | Field-level provenance and authority; no silent overwrite of user-authored fields |
| **I6** | Layout is separate from meaning; moving a component never creates a version |
| **I7** | Versions are immutable; restore creates a proposal |
| **I8** | No component applies to a cloud account |
| **I9** | Zero customer cloud credentials |
| **I10** | No silent loss: unknown types, partial imports, duplicates and failures are preserved, flagged and recoverable |

## 12. Extensibility

### Adding a cloud/kind

1. Add a `ResourceDefinition` YAML under `catalog/definitions/<provider>/`.
2. Define schema, defaults, allowed parents, companions, connection rules, Terraform mapping
   and policy rules.
3. Add catalog tests and a DSL round-trip fixture.
4. Update the Terraform importer/exporter mapping and golden repo.
5. No canvas/UI code should change; forms and palette are generated from the catalog.

### Adding an adapter/integration

1. Add a row to the component matrix in [08 §9](../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix).
2. Add a manifest (direction, write mode, authority, writable fields, conflict policy,
   idempotency, health, failure behaviour).
3. Implement it as a module or an adapter; it may only submit change sets or append evidence.
4. Add contract tests: manifest, golden payload, idempotency, replay, conflict, schema
   compatibility, tenant isolation.
5. Register health with `sync` and expose it on Sync Health.

### Adding a module

See [`contributing.md`](contributing.md#3-adding-a-new-module).

## 13. Deployment topology

### Local (Compose)

One network, one image, two roles. `migrate` runs before `api`/`worker`. Optional LocalStack.
See [`running.md`](running.md).

### Production target (later)

- Managed PostgreSQL with PITR; Redis with persistence/replication; Temporal Cloud or a
  managed cluster; private S3 with versioning and lifecycle rules.
- API behind TLS/ALB, ≥2 instances, no bind mounts, non-root runtime image, secrets from a
  secret manager.
- Worker as a separate autoscaling deployment on the same image/task queue.
- Sandbox runners isolated (no cloud credentials, egress restricted to the registry proxy),
  ephemeral and per-job.
- Backups: RPO ≤ 15 min, RTO ≤ 4 h for beta; restore drill monthly.

## 14. Implemented vs target

| Capability | Today | Target |
| --- | --- | --- |
| App factory, settings, logging, CORS, error envelope | implemented | extend with request IDs and auth errors |
| Health/readiness | implemented | add build/version and dependency detail |
| DB engine/session | implemented | repositories, Unit of Work |
| Data layer (schemas, tables, entities, ORM rows, mappers, migration `0002`) | implemented (73 tables, 13 schemas) | repositories per module |
| Redis client | implemented | cache/pub-sub usage |
| Temporal client/worker | implemented (system ping only) | module workflows/activities |
| Module registry + routers | implemented (15 empty) | real routes |
| Import contracts | implemented | extend as modules grow |
| Domain logic/use cases | stubs (entities + value objects implemented) | per module README |
| Catalog YAML | empty files | 8 MVP kinds + loader |
| Auth/RBAC | stub | Cognito adapter + token scopes |
| Events/outbox/WebSocket | stubs | transactional outbox + WS gateway |
| S3/LLM clients | stubs | version snapshots, artifacts, agents |
| Tests | smoke, architecture, DB-rule guards, data-layer integration | unit/contract/golden repos |

## 15. Decisions to record as ADRs

These ambiguities exist in the product docs and must be decided before implementation. Record
each as a one-page ADR (decision, alternatives, consequences) and update this document.

| # | Question | Recommendation / constraint |
| --- | --- | --- |
| **D1** | Canonical kind IDs: docs use `aws_lambda_function`, `aws.lambda`, `lambda`, and catalog files use `lambda_function.yaml`. | Pick one canonical ID plus aliases in the loader; do not hardcode names in consumers. Terraform-aligned `aws_*` is the least surprising for import/export. |
| **D2** | Edge intent vocabulary: product uses 11 named intents; API types use 7 (`invoke`, `read`, `write`, …). | Define one internal enum + an explicit API mapping; version the vocabulary. |
| **D3** | Architecture ownership: `projects` owns metadata; `warehouse` owns graph. Who owns `headVersionId`? | `projects` owns the architecture row; `versions` owns the head pointer or updates it through an explicit port; no dual writes. |
| **D4** | Version transaction boundary: graph apply + version snapshot must be atomic. | One DB transaction for graph revision/version pointer; write the S3 snapshot before commit and garbage-collect orphans on failure. Or use a two-phase/outbox design with a visible `creating` state. |
| **D5** | Catalog storage: YAML files vs `catalog.*` tables. | Keep `CatalogPort` stable; start files for speed, migrate to DB when authoring/admin UI needs it. |
| **D6** | Proposal ownership: warehouse vs a separate module. | Warehouse owns proposals; agents/imports create them through the warehouse inbound port. |
| **D7** | Authentication provider: Cognito vs local dev auth. | Keep `identity` provider-independent; implement a local dev adapter and a Cognito adapter behind the same port. |
| **D8** | API casing and request IDs. | camelCase at the edge; add request-ID middleware and `requestId` to the error envelope before the first public route. |
| **D9** | Event delivery: direct in-process events vs transactional outbox. | Outbox for durability; Redis pub/sub only for cross-instance fan-out. |
| **D10** | Import/export job ownership: `projects` route vs `terraform`. | `terraform` owns jobs and reports; `projects`/`imports` routes delegate. |
| **D11** | Sandbox runtime: Docker vs gVisor/Firecracker. | Docker for MVP; the activity interface must not leak the runtime. No cloud credentials in any runtime. |
| **D12** | Sync Health: read model vs orchestrator. | Read model/registry; workflows own their work and report status. |

## 16. References

- [Product vision](../../docs/product_context/05-product-vision.md)
- [PRD v3](../../docs/product_context/06-prd-v3.md)
- [MVP plan](../../docs/product_context/07-mvp-plan.md)
- [Architecture sync contracts](../../docs/product_context/08-architecture-sync-contracts.md)
- [API and data structures](../../docs/product_context/api-data-structure.md)
- [Data layer](../../docs/product_context/data-layer.md)
- [Module contract](../app/modules/README.md)
- [Runbook](running.md) · [Contributing](contributing.md)
