# `app/modules/` — bounded contexts

The backend is a **modular monolith**. Each folder under `app/modules/` is a bounded context
with its own domain language, data and public contract. Modules collaborate through ports and
adapters; they do not share tables, ORM models or domain entities.

> **Status (29 Nov 2026):** all 15 modules are registered and mounted; the **data layer is
> implemented** (73 tables in 13 schemas, migration `0002`) and six modules now expose a real
> product surface: **identity, catalog, projects, warehouse, versions, layout, ui_schema, terraform
> and the realtime core**. The remaining modules (dsl, evidence, sync, git_integration, agents, mcp,
> audit) still have repositories/services as scaffolds. The module READMEs are the design contract;
> see [the status table](#13-status) and [`docs/data-model.md`](../../docs/data-model.md).

## 1. What a module is

A module is a vertical slice of the product with **one owner of its data** and a **public
facade**. It is not a folder of helpers, and it is not a layer of the whole app.

A module must be able to answer:

1. What language/entities do I own?
2. What invariants do I enforce?
3. What can others ask me to do (inbound port)?
4. What do I need from others (outbound ports)?
5. What data do I persist, and what can I never write?
6. What events do I emit/consume?
7. What is explicitly out of scope?

If the answer to “who owns this data?” is two modules, the boundary is wrong.

## 2. Standard folder layout

```
<module>/
├── __init__.py               # one-line module description
├── module.py                 # composition root: ModuleSpec
├── api/
│   ├── dependencies.py       # FastAPI dependencies; auth/scope; service wiring
│   ├── router.py             # APIRouter; mounted under /v1
│   └── schemas.py            # Pydantic request/response models (camelCase at edge)
├── application/
│   ├── commands.py           # write intents
│   ├── queries.py            # read intents/handlers
│   ├── dto.py                # output DTOs (no ORM/domain leakage)
│   └── services.py           # use cases: one public method per use case
├── domain/
│   ├── entities.py           # aggregates/entities with invariants
│   ├── value_objects.py      # immutable values
│   ├── events.py             # domain events
│   ├── exceptions.py         # stable OCTO_* codes
│   └── repositories.py       # repository Protocols (not implementations)
├── ports/
│   ├── inbound.py            # public facade Protocol + DTOs
│   └── outbound.py           # capabilities this module needs (Protocols)
├── infrastructure/
│   ├── models.py             # SQLAlchemy ORM models
│   ├── mappers.py            # ORM <-> domain
│   └── repositories.py       # repository implementations
├── adapters/
│   └── *_adapter.py          # implement outbound ports via other modules' inbound ports
├── workflows/                # optional: Temporal workflows/activities
│   ├── workflows.py
│   └── activities.py
└── <special>/                # optional domain-specific subfolder
```

Special folders currently in the repo:

| Folder | Module | Purpose |
| --- | --- | --- |
| `warehouse/domain/change_set/` | warehouse | Change-set ops, envelope, pipeline, validators, conflicts |
| `agents/graph/` | agents | LangGraph state, nodes, compiled graph |
| `evidence/application/normalizers/` | evidence | Scanner/cost output → stable evidence |
| `catalog/definitions/` | catalog | YAML resource definitions |
| `sync/manifests/` | sync | Adapter manifests |
| `terraform/templates/` | terraform | HCL templates |

### Layer responsibilities

| Layer | May do | Must not do |
| --- | --- | --- |
| `api/` | Parse HTTP, validate Pydantic, call application service, map errors | Business rules, SQL, direct repository access |
| `application/` | Orchestrate one use case, own transaction boundary, call ports | HTTP/ORM/workflow decorators, domain invariant duplication |
| `domain/` | Entities, values, invariants, events, repository/port Protocols | Import FastAPI, SQLAlchemy, Temporal, LangGraph, OpenAI, Redis, boto3, `app.core` |
| `ports/` | Define stable contracts + DTOs | Import infrastructure or other modules' internals |
| `infrastructure/` | Persist/read, map, external SDKs | Import another module's infra/repositories |
| `adapters/` | Translate + call another module's inbound port | Contain business rules; call another module's domain/application/infra |
| `workflows/` | Deterministic orchestration; activities with I/O | Business rules that belong in domain; direct HTTP/ORM in workflow code |
| `module.py` | Wire the module, expose `MODULE` | Become a god service or import-time side effects |

## 3. The layer rule (enforced)

`import-linter` enforces, inside each module:

```
module
  └── api | workflows
        └── infrastructure | adapters
              └── application
                    └── ports
                          └── domain
```

and across modules:

- **Modules are independent.**
- The **only** allowed cross-module import is:
  ```
  app.modules.<consumer>.adapters.**  →  app.modules.<provider>.ports.inbound
  ```
- Domain layers are pure (no web/ORM/workflow/LLM/Redis/boto3/`app.core`).
- The shared kernel (`app.core`, `app.shared`) does not import modules.

If you need a new crossing, add an outbound port + adapter; do not import the provider's
service, model or repository. If the contract genuinely must change, update the import-linter
config deliberately and record an ADR.

> Note: the layer order allows `api` to import `application`; it does **not** mean an API route
> may import another module's API. Cross-module data always goes through the inbound port.

## 4. Module catalog

| Module | One-line purpose | Owns | README |
| --- | --- | --- | --- |
| `identity` | Users, orgs, members, roles, tokens | Tenant and principal data | [identity](identity/README.md) |
| `projects` | Projects and architectures | Project/architecture metadata | [projects](projects/README.md) |
| `catalog` | Resource kinds as data | Kind definitions, schemas, rules | [catalog](catalog/README.md) |
| `warehouse` | Canonical graph and change sets | Components, connections, provenance, proposals | [warehouse](warehouse/README.md) |
| `layout` | Presentation state per view | Positions, sizes, viewport, routing | [layout](layout/README.md) |
| `versions` | Immutable snapshots | Versions, diffs, restore | [versions](versions/README.md) |
| `dsl` | `.octo` language | Lexer/parser/printer, diagnostics | [dsl](dsl/README.md) |
| `terraform` | Terraform/OpenTofu bridge | Import jobs, sanitizer, HCL exporter | [terraform](terraform/README.md) |
| `evidence` | Findings and estimate snapshots | Runs, evidence, findings, estimates | [evidence](evidence/README.md) |
| `cost` | In-house cost engine | SKU catalog, rate cards, estimates + hidden costs | [cost](cost/README.md) |
| `sync` | Adapter registry and health | Manifests, Sync Health, quarantine | [sync](sync/README.md) |
| `git_integration` | GitHub loop | Webhooks, PR comments, proposal PRs | [git_integration](git_integration/README.md) |
| `agents` | Octopoda agent | Sessions, LangGraph runs, tool calls | [agents](agents/README.md) |
| `mcp` | MCP server | Tools, transport, scopes | [mcp](mcp/README.md) |
| `ui_schema` | Backend-driven UI | View models, form schemas, controllers | [ui_schema](ui_schema/README.md) |
| `audit` | Append-only audit log | Audit events | [audit](audit/README.md) |

## 5. Module dependency map

This is the **design target**. Arrows are “consumer → provider through an adapter”. The
foundations (`identity`, `catalog`, `audit`) are used widely and omitted from most edges for
readability.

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

### Why this shape

- **`warehouse` is the center.** Every semantic write goes through it. Modules that author
  (`dsl`, `terraform`, `agents`, `mcp`) call its facade; they never write components directly.
- **`versions` is one-way.** Warehouse creates a version and passes the snapshot; versions
  never calls warehouse and never mutates the graph. Restore is orchestrated by warehouse using
  a version snapshot.
- **`sync` is a read model.** Adapters report health to it; it does not orchestrate them.
- **`git_integration` is an adapter.** It receives GitHub events, triggers `terraform` import,
  asks `warehouse` for proposals, reads `evidence` for PR deltas and reports to `sync`.
- **`mcp` and `agents` are separate entry points.** Both use the same module facades. MCP is a
  transport for external agents; the agents module implements Octopoda's own agent. Neither
  calls the other.
- **`ui_schema` is a projection.** It composes graph + layout + catalog into view models/forms.
  It does not persist business state.

If you find a cycle, do not add a back-edge. Choose one:

1. invert the dependency with a port owned by the callee,
2. move the coordination to a third module,
3. publish an event and make the other side a consumer,
4. create a read model.

## 6. How modules collaborate

### 6.1 Synchronous — inbound port + adapter

Example: warehouse validating a component against the catalog.

```python
# app/modules/catalog/ports/inbound.py
class CatalogFacade(Protocol):
    async def get_kind(self, kind: str) -> KindDTO: ...
    async def validate_component(self, spec: ComponentSpecDTO) -> ValidationResultDTO: ...


# app/modules/warehouse/ports/outbound.py
class CatalogPort(Protocol):
    async def validate_component(self, spec: ComponentSpecDTO) -> ValidationResultDTO: ...


# app/modules/warehouse/adapters/catalog_adapter.py
class CatalogAdapter:
    def __init__(self, catalog: CatalogFacade) -> None:
        self._catalog = catalog

    async def validate_component(self, spec: ComponentSpecDTO) -> ValidationResultDTO:
        return await self._catalog.validate_component(spec)


# app/modules/warehouse/module.py — wiring only
MODULE = ModuleSpec(name="warehouse", router=router)
```

Rules:

- The consumer defines the port it needs; the provider defines the facade it offers. The DTOs
  live with the **provider's inbound port** so both sides share one contract.
- The adapter is thin: translation, no business rules.
- The provider must not return ORM objects or its internal entities.
- Call only the operations you need; a broad facade is a coupling smell.
- If the call is on a latency-critical path, measure it; the modular monolith still has
  in-process cost, but the bigger risk is hidden transaction coupling.

### 6.2 Asynchronous — Temporal

Use Temporal when:

- work exceeds a request budget (import, export, scan, agent run, GitHub sync),
- it must survive restarts,
- it calls external tools or networks,
- it needs retries, timeouts, cancellation or visibility.

Pattern:

```
API → start workflow (workflow_id = job/run id) → 202 + job resource
worker → workflow (deterministic) → activities (I/O, idempotent) → module ports
job/run status persisted by the owning module
progress streamed over WebSocket
```

Modules register workflows/activities through `ModuleSpec`:

```python
MODULE = ModuleSpec(
    name="terraform",
    router=router,
    workflows=(ImportWorkflow, ExportWorkflow),
    activities=(fetch_plan, sanitize_plan, parse_plan, render_hcl),
)
```

Do not call another module's workflow directly. Start it through the owning module's inbound
port or an application service, or publish an intent event. The worker executes the workflow.

### 6.3 Asynchronous — events/outbox

Use events for **notifications and read-model updates**, not for the primary write path unless
the product explicitly tolerates eventual consistency.

```
warehouse apply (transaction)
  ├── graph state + change log
  └── outbox row (commit atomically)
        └── relay → WebSocket / audit / read models
```

Consumers must:

- dedupe by event ID,
- tolerate at-least-once delivery,
- not assume event order equals revision order (use the server revision),
- never use an event to bypass validation or write another module's data.

### 6.4 What not to do

| Anti-pattern | Why |
| --- | --- |
| Importing another module's ORM model | Couples schemas and bypasses invariants |
| Direct SQL across module tables | Hidden writes, tenant leaks, impossible refactors |
| Calling another module's repository | Skips the public contract |
| Sharing domain entities between modules | Couples language and lifecycle |
| Two-phase commit across modules | Complexity, failure modes; use one coordinator/outbox |
| `asyncio.create_task` for durable work | Lost on restart, no retry/visibility |
| `import app.modules.x` in `application/` or `domain/` | Breaks the independence contract |
| Publishing events before commit | Consumers see data that may roll back |

## 7. The write path (all modules)

Every semantic change follows the same pipeline, regardless of origin (canvas, DSL, import,
agent, MCP, template):

```mermaid
flowchart LR
    A[Author] --> B[Change set envelope]
    B --> C[Schema validation]
    C --> D[Authorization]
    D --> E[Revision check]
    E --> F[Catalog validation]
    F --> G[Graph validation]
    G --> H[Policy validation]
    H --> I[Conflict detection]
    I --> J[Atomic apply]
    J --> K[Graph revision + change log]
    K --> L[Version / evidence / events]
```

Who may skip steps:

| Origin | Behaviour |
| --- | --- |
| User DSL/canvas | Validate; apply directly unless destructive/policy-relevant, then approval |
| Terraform import | Always a **proposal** |
| Agents / MCP | Always a **proposal**; human/policy approval required |
| Scanners/cost | Append evidence only; no graph change |
| Layout | Separate LWW document; no graph change |
| Restore | Creates a **proposal**; never overwrites head |

The warehouse owns the pipeline. Other modules must not reimplement parts of it. See
[`warehouse/domain/change_set/README.md`](warehouse/domain/change_set/README.md).

## 8. Data ownership

| Module | Writes (owned tables) | Reads via |
| --- | --- | --- |
| identity | organizations, users, memberships, api_tokens | its own tables |
| projects | projects, architectures, repo bindings | identity (org/member) |
| catalog | kind definitions | its own files/tables |
| warehouse | graph revisions, components, connections, provenance, change_sets, change_log, proposals, conflicts | catalog, projects, versions |
| layout | layouts | projects, warehouse |
| versions | versions | projects, object storage |
| dsl | none | catalog, warehouse |
| terraform | import/export jobs, source maps | catalog, projects, warehouse, versions |
| evidence | runs, evidence, findings, estimates, waivers | catalog, warehouse, versions, terraform |
| sync | adapters, sync state, attempts, quarantine | projects |
| git_integration | git connections, webhook deliveries, PRs, comments | projects, terraform, warehouse, versions, evidence |
| agents | agent sessions, messages, runs, tool calls | catalog, projects, warehouse, dsl, versions, evidence |
| mcp | none | catalog, projects, warehouse, versions, evidence, sync |
| ui_schema | none | catalog, projects, warehouse, layout |
| audit | audit_events | none (receives events) |

Cross-module **reads** are allowed through inbound ports. Cross-module **writes** are not;
coordinate via change sets, evidence append or events.

## 9. API ownership

- Module routers are mounted under `/v1` by `app/api/router.py`.
- The module router **does not** repeat `/v1`.
- Use `/v1/orgs/{orgId}/...` for tenant-scoped resources (target contract); the module owns its
  sub-path and validates org/project/architecture scope.
- `GET /v1/me`, `GET /v1/catalog`, `POST /v1/dsl/parse` are global, not org-scoped.
- Long work: `202` + job/run resource; progress over WebSocket.
- Errors: `OctopodaError` subclasses with stable codes; no `HTTPException` in application code.
- Export OpenAPI with `make openapi`; the frontend consumes the generated schema.

Route ownership:

| Path prefix | Module |
| --- | --- |
| `/v1/me`, `/v1/orgs`, `/v1/orgs/{id}/members`, `/v1/orgs/{id}/tokens` | identity |
| `/v1/orgs/{id}/projects`, `/v1/projects/{id}`, `/v1/projects/{id}/architectures`, `/v1/architectures/{id}` | projects |
| `/v1/catalog` | catalog |
| `/v1/architectures/{a}/graph`, `/v1/architectures/{a}/change-sets`, `/v1/change-sets/{id}`, `/v1/architectures/{a}/proposals`, `/v1/proposals/{id}` | warehouse |
| `/v1/orgs/{id}/architectures/{a}/layout` | layout (implemented flat: `/v1/architectures/{a}/layout`) |
| `/v1/orgs/{id}/architectures/{a}/versions...` | versions (implemented flat: `/v1/architectures/{a}/versions`, `…/diff`) |
| `/v1/dsl/parse`, `/v1/dsl/print` | dsl |
| `/v1/projects/{id}/imports`, `/v1/imports/{id}`, `/v1/imports/{id}/logs`, `/v1/architectures/{a}/versions/{v}/exports`, `/v1/exports/{id}` | terraform (implemented) |
| `/v1/runs`, `/v1/findings`, `.../estimate` | evidence |
| `/v1/projects/{id}/sync-health`, `/v1/adapters/...` | sync |
| `/v1/adapters/github/...`, `.../pull-request` | git_integration |
| `/v1/projects/{id}/agent/...` | agents |
| MCP transport (`/v1/mcp` target) | mcp |
| `/v1/architectures/{a}/ui/...` | ui_schema (implemented as `/v1/architectures/{a}/view`) |
| `/v1/audit` | audit |

Identity, catalog, projects, **warehouse**, **versions**, **layout**, **ui_schema** and
**terraform** (imports, progress log, exports, artifact) routes are implemented, plus the core
realtime surface (`/v1/ws`, `/v1/ws/ticket`); the rest of the table is the design target. Note the **hybrid shape** P1 settled on and P2 followed: collections stay nested
under their scope (`/v1/orgs/{id}/projects`), while a single resource and its sub-resources are
addressed flat (`/v1/projects/{id}`, `/v1/architectures/{a}/change-sets`, `/v1/change-sets/{cs}`)
because the row carries its tenant and the composition root re-checks it.

Warehouse is the one module whose writes are **not** ordinary POSTs: a graph mutation is a typed
change set applied atomically at a known revision, with `Idempotency-Key` required and a stored
rejection returned as a 4xx body (`details.issues`). Its `/v1/architectures/{a}/graph` and
`/v1/architectures/{a}/components/{c}` reads are what the canvas and `ui_schema` consume, and
`WarehousePort` is the in-process equivalent for other modules — no module reads warehouse tables.
The full target contract is in
[`api-data-structure.md`](../../../docs/product_context/api-data-structure.md).

## 10. Transactions, consistency and failure

- A single use case should own one transaction. Do not span two modules' transactions in a
  casual way.
- The one acknowledged cross-module transaction is **warehouse apply + version creation**
  (design decision D4). It must be explicit, tested, and documented. If it cannot be atomic,
  fail closed and expose a recovery state.
- Long workflows are sagas: each step records its own outcome; compensate or mark failed; never
  leave a "clean-looking" partial import.
- External calls (GitHub, S3, scanners, LLM) happen in activities, not in a database
  transaction.
- Retries must be idempotent. Use `Idempotency-Key`, workflow IDs and unique constraints.
- Failures must be visible: status, last error, retry count, quarantine. No silent drops.

## 11. Events per module (target)

| Module | Emits | Consumes |
| --- | --- | --- |
| identity | `member.changed`, `org.created`, `token.revoked` | — |
| projects | `project.created`, `project.archived`, `architecture.created` | — |
| catalog | `catalog.updated` (internal) | — |
| warehouse | `graph.patched`, `change_set.status`, `conflict.detected`, `proposal.created/updated` | — |
| layout | `layout.changed` | — |
| versions | `version.created` | `change_set.applied` (or coordinated directly) |
| dsl | — | — |
| terraform | `import.completed`, `export.completed`, `job.progress` | — |
| evidence | `job.progress`, `evidence.attached`, `run.finished` | `version.created` (optional) |
| sync | `sync.status` | adapter health reports |
| git_integration | `pull_request.opened`, `git.sync.completed` | GitHub webhook |
| agents | `agent.stream`, `agent.done` | — |
| mcp | — | — |
| ui_schema | — | — |
| audit | — | all auditable events |

Exact event names/payloads must be finalized with the API contract (see
[`api-data-structure.md`](../../../docs/product_context/api-data-structure.md) and
[08 §8.2](../../../docs/product_context/08-architecture-sync-contracts.md#82-websocket-events)).

## 12. Testing a module

Minimum for a module with behaviour:

1. **Domain unit tests** — invariants, transitions, error codes.
2. **Application tests** — use cases with fake outbound ports.
3. **Infrastructure tests** — repository mapping/queries/tenant scoping against Postgres.
4. **API tests** — status codes, camelCase, auth/scope, error envelope.
5. **Contract tests** — inbound port facade, adapter manifest/tool schema.
6. **Architecture test** — `uv run lint-imports` (central, no per-module code).

Module-specific test focus is in each README. Cross-cutting strategy is in
[`../../tests/README.md`](../../tests/README.md).

## 13. Status

| Module | Wired | Domain | Application | DB rows/mappers | Repositories | Routes | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| identity | yes | entities | stub | yes | stub | empty | no auth yet |
| projects | yes | entities | stub | yes | stub | empty | |
| catalog | yes | entities | **kinds live** | yes | **icons + kinds** | **kinds API** | 19 AWS kinds seeded from the provider schema |
| warehouse | yes | entities + change-set ops | **live** | yes | **live** | **live** | pipeline, provenance, proposals, graph/port |
| layout | yes | entities | stub | yes | stub | empty | |
| versions | yes | entities | **live** | yes | **live** | **live** | immutable versions; evidence refs deferred |
| dsl | yes | AST/parser stubs | stub | stateless | — | empty | no tables |
| terraform | yes | entities | **live** | yes | **live** | **live** | import, render, export; `render` serves evidence |
| evidence | yes | entities | **live (M1)** | yes | **live** | **live** | Checkov + in-house cost; local sandbox; execution backend next |
| sync | yes | entities | stub | yes | stub | empty | manifests `.gitkeep` only |
| cost | yes | SKUs + estimates | **live** | yes | **live** | **live** | engine, rate cards, AWS ingestion; evidence snapshots |
| execution | yes | workspaces | **live** | yes | **live** | **live** | Go engine workspaces + terminal; scan workflow is M2 |
| git_integration | yes | entities | stub | yes | stub | empty | workflow stubs |
| agents | yes | entities | stub | yes | stub | empty | graph/tools stubs; pgvector |
| mcp | yes | tool stubs | stub | stateless | — | empty | no tables |
| ui_schema | yes | view-model stubs | stub | stateless | — | empty | no tables |
| audit | yes | entities | stub | yes | stub | empty | |

“Wired” means `MODULE` is registered and an (empty) router is mounted. “DB rows/mappers” means the
ORM row, entity/value objects and mapper exist in migration `0002`; it does not mean a repository
or use case is implemented. Stateless modules have no tables.

## 14. Adding a module

Follow [`../../docs/contributing.md`](../../docs/contributing.md#3-adding-a-new-module). In
short:

1. Create the folder layout and `module.py`.
2. Add the name to `MODULE_NAMES`.
3. Add it to both import-linter contracts.
4. Write the module README (use the existing status/contract template).
5. Add it to the tables in this document, the root README and `docs/architecture.md`.
6. Add a smoke test and the first real use case.

## 15. Review checklist for a module PR

- [ ] Does the module own exactly one kind of data?
- [ ] Are all cross-module calls through adapters → inbound ports?
- [ ] Does the domain layer stay framework-free?
- [ ] Is every graph write a change set (no direct repository writes)?
- [ ] Are tenant scope and authorization enforced server-side?
- [ ] Are external calls in activities/adapters, not in transactions?
- [ ] Are failures visible and retryable?
- [ ] Are events post-commit and idempotent?
- [ ] Does the README match the code and state status honestly?
- [ ] Do unit/application/API/contract tests cover the new invariant?

## Related

- [Backend overview](../../README.md)
- [Application shell](../README.md)
- [Shared kernel](../core/README.md)
- [Architecture](../../docs/architecture.md)
- [Product sync contract](../../../docs/product_context/08-architecture-sync-contracts.md)
- [API/data structures](../../../docs/product_context/api-data-structure.md)
