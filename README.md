# Octopoda backend

FastAPI **modular monolith** for the Octopoda warehouse: the canonical architecture graph, typed
change sets, immutable versions, evidence, Sync Health, Terraform import/export, and read/propose
access for agents through MCP (client guides: [docs/mcp](../docs/mcp/README.md)). Durable workflows run on **Temporal**.

> **Status (30 Nov 2026): warehouse + import/export + cost + evidence M1 are live.**
> The app boots, connects to Postgres/Redis/Temporal, mounts every module router and exposes
> `/health` + `/ready`. Identity, catalog, projects, warehouse (change sets, graph, provenance,
> proposals), versions, layout, `ui_schema`, realtime, Terraform import/export, the in-house cost
> engine and evidence M1 (scan runs, Checkov findings, cost snapshots, `EvidencePort`) are
> implemented; migration head is `0007_evidence_findings`. **The remaining modules (dsl, sync,
> git_integration, agents, mcp, audit) and the execution-engine scan sandbox are still being
> built.** Every module folder has a README that is the design contract for its boundary — read it
> before assuming behaviour; [evidence/PLAN.md](app/modules/evidence/PLAN.md) records the evidence
> decisions and its M2 work.

Octopoda is the **warehouse for solution architecture**. The product thesis, requirements and
technical contracts are in [`../docs/product_context/`](../docs/product_context/):

| Document | Why read it |
| --- | --- |
| [Overview](../docs/product_context/overview.md) | Vision, users, features, end-to-end workflow |
| [Product vision](../docs/product_context/05-product-vision.md) | Warehouse thesis, principles, three-year direction |
| [PRD v3](../docs/product_context/06-prd-v3.md) | MVP scope, requirements, release gates |
| [MVP plan](../docs/product_context/07-mvp-plan.md) | Stages, work breakdown, demo, tests |
| [Sync contracts](../docs/product_context/08-architecture-sync-contracts.md) | **Canonical invariants**, change sets, adapters, sync lifecycle |
| [API and data structures](../docs/product_context/api-data-structure.md) | Target REST/WebSocket/MCP surface |
| [Data layer](../docs/product_context/data-layer.md) | Catalog/Postgres design |
| [Tools](../docs/product_context/tools.md) | Stack decisions |
| [UI contract](../docs/product_context/ui-contract.md) | Backend-driven view models |

> **Naming note.** The historical `IMPLEMENTATION_PLAN.md` assumed NestJS. This folder is the
> current implementation: **Python 3.13 + FastAPI**, consistent with `tools.md`. Treat the code
> and this README as authoritative for the backend.

## What this service owns

| Role | Entry point | Responsibility |
| --- | --- | --- |
| **API** | `uvicorn app.main:app` | REST, WebSocket, MCP transport, auth, validation, reads |
| **Worker** | `python -m app.worker.main` | Temporal workflows: imports, exports, scans, sync, agent runs |

Both roles share the same modules and database.

**In scope (MVP):** org/project/architecture hierarchy; the component/connection graph with
provenance; atomic change sets; immutable versions; `.octo` DSL; Terraform import/export;
findings and cost; Sync Health; GitHub CI/PR loop; MCP read/propose/validate; audit.

**Explicit non-goals:** `terraform apply` or any cloud write, customer cloud credentials, live
proof lab, cloud discovery/drift, multi-cloud/Kubernetes, billing automation, SSO/SCIM.

## Stack

| Area | Choice |
| --- | --- |
| Language / runtime | Python 3.13, uv, `pyproject.toml` + `uv.lock` |
| Web | FastAPI, Pydantic v2, pydantic-settings, Uvicorn |
| Persistence | PostgreSQL 17 + pgvector, SQLAlchemy 2 async, asyncpg, Alembic |
| Cache / pub-sub | Redis 8 |
| Durable workflows | Temporal 1.32 |
| Object storage | S3 (LocalStack locally) |
| LLM / agents | OpenAI, Amazon Bedrock client stubs, LangGraph |
| Agent protocol | MCP (Python SDK) |
| Quality | Ruff, mypy (strict), pytest, import-linter |
| Packaging | Multi-stage Docker (`dev` hot reload, `runtime` non-root), Compose |

## Quick start (Docker Compose)

Prerequisites: Docker 24+ with Compose **2.24+** (the prod override uses `!reset`); free ports
`8000`, `5432`, `6379`, `7233`, `8080` (and `4566` for LocalStack).

```bash
cd octopoda-backend
cp .env.example .env
docker compose up -d --build
docker compose ps
```

The stack starts Postgres (pgvector image), Redis, Temporal (schema + namespace + UI), runs
Alembic (`migrate`), then starts `api` and `worker`. The first build takes a few minutes.

| URL | What |
| --- | --- |
| <http://localhost:8000/docs> | API docs / OpenAPI |
| <http://localhost:8000/health> | Liveness |
| <http://localhost:8000/ready> | Readiness (db, redis, temporal) |
| <http://localhost:8080> | Temporal UI (namespace `default`) |
| `localhost:5432` | Postgres (bound to loopback by Compose) |
| `localhost:6379` | Redis |
| `localhost:7233` | Temporal gRPC |
| <http://localhost:4566> | LocalStack S3, only with `--profile aws` |

```bash
docker compose logs -f api worker
docker compose exec api bash
docker compose down            # keep volumes
docker compose down -v         # delete all local data
docker compose --profile aws up -d localstack
```

The `octopoda-artifacts` bucket is not created automatically yet; create it with the AWS CLI
before exercising storage paths.

**Production-like run:** `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build`
builds the slim `runtime` image, removes bind mounts and runs Uvicorn with 2 workers. It is not a
production deployment recipe; see [running](docs/running.md) and
[architecture](docs/architecture.md#13-deployment-topology).

## Local development

```bash
uv sync
cp .env.example .env                       # if not already present
docker compose up -d postgres redis temporal temporal-namespace
uv run alembic upgrade head

# terminal 1
uv run uvicorn app.main:app --reload --port 8000
# terminal 2
uv run python -m app.worker.main
```

`.env.example` targets `localhost` for host processes; Compose overrides container hostnames.
`temporal-namespace` is one-shot and exits after registering the namespace. See
[`docs/running.md`](docs/running.md) for the full runbook.

## Architecture

```mermaid
flowchart LR
    subgraph Clients
        Studio[Studio / web]
        Agents[External agents via MCP]
        GH[GitHub Action / webhooks]
    end
    subgraph Backend["octopoda-backend"]
        API[API<br/>FastAPI · /v1 · WS]
        Modules[15 bounded-context modules]
        Worker[Worker<br/>Temporal]
    end
    subgraph Infra
        PG[(PostgreSQL + pgvector)]
        Redis[(Redis)]
        Temporal[(Temporal)]
        S3[(S3 / LocalStack)]
        Sandbox["Sandbox: tofu · scanners · infracost"]
    end
    Studio --> API
    Agents --> API
    GH --> API
    API --> Modules
    Worker --> Modules
    Modules --> PG
    Modules --> Redis
    API --> Temporal
    Worker --> Temporal
    Modules --> S3
    Worker --> Sandbox
```

There is deliberately **no arrow to a customer cloud account**. The backend never accepts cloud
credentials and never applies changes.

### Request path

```
HTTP → app.main → /v1 router (module registry) → module api/router
     → api/dependencies (auth, session, scope)
     → application service → domain rules → ports → infrastructure / adapters
     → response schema (camelCase) + stable error envelope
```

### Write path (never bypass)

```
DSL / canvas / import / agent / MCP
  → typed change set (base revision + actor + source + idempotency key)
  → warehouse pipeline: schema → authz → revision → catalog → graph → policy → conflict
  → atomic apply: graph revision + change log + outbox
  → immutable version (optional/requested)
  → events → WebSocket / PR comment / audit
```

Only `warehouse` applies semantic changes. Layout is a separate LWW document and never creates a
version. Proposals are change sets awaiting human/policy approval. See
[`docs/architecture.md`](docs/architecture.md) and
[`warehouse/domain/change_set`](app/modules/warehouse/domain/change_set/README.md).

### Module rules (enforced by `uv run lint-imports`)

1. Modules are independent. Only `adapters/` may import another module, and only its
   `ports.inbound`.
2. Layers point inward:
   `module → api | workflows → infrastructure | adapters → application → ports → domain`.
3. `domain/` is pure: no FastAPI, SQLAlchemy, Temporal, LLM SDKs or `app.core`.
4. `core/` and `shared/` never import modules.

## Modules

| Module | Owns | Why it exists |
| --- | --- | --- |
| [identity](app/modules/identity/README.md) | Orgs, users, members, roles, tokens | Tenant and principal boundary; server-side authorization |
| [projects](app/modules/projects/README.md) | Projects, architectures, repo binding | Org → project → architecture hierarchy |
| [catalog](app/modules/catalog/README.md) | Resource kind definitions | Kinds as data: schemas, parents, connections, companions |
| [warehouse](app/modules/warehouse/README.md) | Graph, change sets, proposals, provenance | The canonical model and only write path |
| [layout](app/modules/layout/README.md) | Positions, sizes, viewport | Presentation state, never semantics |
| [versions](app/modules/versions/README.md) | Immutable snapshots, diffs, restore | Freeze the graph + evidence at a point in time |
| [dsl](app/modules/dsl/README.md) | `.octo` lexer/parser/printer | Code-first authoring and agent-friendly text |
| [terraform](app/modules/terraform/README.md) | `plan.json` importer, HCL exporter | Round-trip between Git/IaC and the warehouse |
| [evidence](app/modules/evidence/README.md) | Findings, cost, runs, normalizers | Deterministic evidence pinned to components |
| [sync](app/modules/sync/README.md) | Adapter registry, Sync Health, quarantine | Make integration freshness visible |
| [git_integration](app/modules/git_integration/README.md) | Webhooks, PR comments, proposal PRs | The Git loop without cloud credentials |
| [agents](app/modules/agents/README.md) | Sessions, LangGraph runs, tools | Requirements → `.octo` proposal, human-approved |
| [mcp](app/modules/mcp/README.md) | MCP server and tools | External agents read/propose/validate, never apply |
| [ui_schema](app/modules/ui_schema/README.md) | View models, forms, controllers | Backend-driven UI, no hardcoded resource forms |
| [audit](app/modules/audit/README.md) | Append-only audit events | Reconstruct who did what, when |

Full module contract, dependency map and anti-patterns:
[`app/modules/README.md`](app/modules/README.md).

## Repository layout

```
octopoda-backend/
├─ app/
│  ├─ main.py            FastAPI factory + lifespan
│  ├─ api/               /v1 aggregator, /health, /ready, shared deps
│  ├─ core/              shared kernel (config, db, cache, temporal, events, storage, llm)
│  ├─ modules/           15 bounded contexts
│  ├─ shared/            base primitives
│  └─ worker/main.py     Temporal worker
├─ docs/                 architecture, running, contributing, index
├─ tests/                unit, architecture, contract, integration
├─ migrations/           Alembic env + baseline pgvector revision
├─ docker/               Postgres init, Temporal config/scripts
├─ scripts/              OpenAPI export etc.
├─ Dockerfile            dev + runtime targets
├─ docker-compose.yml    local stack
├─ docker-compose.prod.yml
├─ Makefile              common commands
├─ pyproject.toml        deps, Ruff, mypy, pytest, import-linter
└─ .env.example
```

Folder documentation: [`app/`](app/README.md) · [`core/`](app/core/README.md) ·
[`modules/`](app/modules/README.md) · [`api/`](app/api/README.md) ·
[`shared/`](app/shared/README.md) · [`worker/`](app/worker/README.md) ·
[`tests/`](tests/README.md) · [`migrations/`](migrations/README.md) ·
[`docker/`](docker/README.md) · [`scripts/`](scripts/README.md).

## Configuration

Settings are typed in [`app/core/config.py`](app/core/config.py) and read from env/`.env`.
[`.env.example`](.env.example) is canonical.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENVIRONMENT` | `local` | `local`, `test`, `staging`, `production` |
| `DEBUG` / `LOG_LEVEL` / `LOG_JSON` | `false` / `INFO` / `false` | App/logging |
| `API_PREFIX` | `/v1` | Module routers |
| `CORS_ORIGINS` | `["http://localhost:5173"]` | JSON list |
| `DATABASE_URL` | `postgresql+asyncpg://...` | Async SQLAlchemy |
| `DATABASE_POOL_SIZE` | `10` | Pool |
| `REDIS_URL` | `redis://localhost:6379/0` | Cache/pub-sub (realtime fan-out) |
| `REALTIME_ENABLED` / `REALTIME_INTERVAL_SECONDS` | `true` / `0.25` | Outbox relay in the API lifespan |
| `TEMPORAL_HOST` / `NAMESPACE` / `TASK_QUEUE` | `localhost:7233` / `default` / `octopoda-main` | Durable workflows |
| `R2_ARTIFACTS_BUCKET` | unset | R2 bucket for plans/bundles; unset = reuse `R2_ASSETS_BUCKET` |
| `S3_ENDPOINT_URL` / `S3_BUCKET` / `AWS_REGION` | LocalStack / `octopoda-artifacts` / `me-central-1` | Artifact storage **fallback** when R2 is not configured |
| `ARTIFACTS_DIR` | `var/artifacts` | Local artifact root when S3 is unset |
| `TERRAFORM_PLUGIN_DIR` | unset | Enables `terraform init/validate` for exports (else `fmt` only) |
| `TERRAFORM_TEMPORAL_ENABLED` | `false` | Run imports/exports on Temporal; off = in-process runner |
| `OPENAI_API_KEY` | unset | Agent features (not wired yet) |

Never commit `.env` or real credentials. The backend intentionally has **no field** for cloud
provider keys.

## API today

| Method | Path | Status |
| --- | --- | --- |
| `GET` | `/health` | implemented |
| `GET` | `/ready` | implemented |
| `GET` | `/docs`, `/openapi.json` | FastAPI |
| `GET` | `/v1/catalog/icons` | implemented |
| `GET` | `/v1/catalog/icons/{key}` | implemented |
| `GET` | `/v1/catalog/kinds` | implemented (19 AWS kinds, palette summaries) |
| `GET` | `/v1/catalog/kinds/{typeKey}` | implemented (full config JSON Schema) |
| `POST` | `/v1/auth/dev-token` | implemented (local/test only) |
| `GET` | `/v1/me` | implemented |
| `POST` | `/v1/orgs` | implemented |
| `GET` | `/v1/orgs/{org}` | implemented (public id or slug) |
| `GET`, `POST` | `/v1/orgs/{org}/tokens` | implemented |
| `DELETE` | `/v1/orgs/{org}/tokens/{tokenId}` | implemented |
| `GET`, `POST` | `/v1/orgs/{org}/projects` | implemented (list / create) |
| `GET`, `PATCH` | `/v1/projects/{project}` | implemented (read / rename / archive) |
| `GET`, `POST` | `/v1/projects/{project}/architectures` | implemented (list / create) |
| `GET`, `PATCH` | `/v1/architectures/{architecture}` | implemented (read / rename / archive) |
| `POST` | `/v1/architectures/{architecture}/change-sets` | implemented (atomic apply; `Idempotency-Key` required) |
| `POST` | `/v1/architectures/{architecture}/change-sets/validate` | implemented (dry run) |
| `GET` | `/v1/change-sets/{changeSet}` | implemented (status, validation, conflicts) |
| `POST` | `/v1/change-sets/{changeSet}/resolve` | implemented (`mine` / `theirs`) |
| `GET` | `/v1/architectures/{architecture}/graph` | implemented (head graph) |
| `GET` | `/v1/architectures/{architecture}/components/{component}` | implemented (+ per-path provenance) |
| `GET` | `/v1/architectures/{architecture}/versions` | implemented (history, cursor-paged) |
| `GET` | `/v1/architectures/{architecture}/versions/{version}` | implemented (graph rebuilt from the manifest) |
| `GET` | `/v1/architectures/{architecture}/diff?from=&to=` | implemented (added / changed / removed) |
| `POST` | `/v1/architectures/{architecture}/versions/{version}/restore` | implemented (creates a proposal) |
| `GET`, `PUT` | `/v1/architectures/{architecture}/layout` | implemented (LWW; `?mine=true`; never bumps the graph) |
| `GET` | `/v1/architectures/{architecture}/view` | implemented (`DynamicComponent` tree) |
| `GET` | `/v1/architectures/{architecture}/view/kinds/{kind}` | implemented (inspector form schema) |
| `POST` | `/v1/ws/ticket` | implemented (60 s ticket) |
| `WS` | `/v1/ws?ticket=…` | implemented (outbox events, at-least-once) |
| `GET`, `POST` | `/v1/architectures/{architecture}/proposals` | implemented (list / propose) |
| `GET` | `/v1/proposals/{proposal}` | implemented |
| `POST` | `/v1/proposals/{proposal}/accept`, `.../reject` | implemented (people only) |
| `POST` | `/v1/projects/{project}/imports` | implemented (multipart `plan.json`; `Idempotency-Key`) |
| `GET` | `/v1/imports/{import}` | implemented (status, coverage, unmapped, proposal id) |
| `GET` | `/v1/imports/{import}/logs` | implemented (progress from the outbox) |
| `POST` | `/v1/architectures/{architecture}/versions/{version}/exports` | implemented (deterministic HCL; `Idempotency-Key`) |
| `GET` | `/v1/exports/{export}` | implemented (status, bundle hash, diagnostics, URL) |
| `GET` | `/v1/exports/{export}/artifact` | implemented (module zip) |
| `GET` | `/v1/...` | other product routes are still empty |

Planned contracts: [API/data structures](../docs/product_context/api-data-structure.md) and
[08 §8](../docs/product_context/08-architecture-sync-contracts.md#8-api-and-event-surface).
Conventions: camelCase at the edge, prefixed ULIDs, UTC ISO timestamps, cursor pagination,
`Idempotency-Key` on work-starting POSTs, stable `OCTO_*` errors, tenant scope from path +
principal (the envelope carries `requestId`).

The warehouse is the only writer of graph state: `POST .../change-sets` is the sole mutation path,
it applies one transaction at a known `baseRevision`, and it replays an `Idempotency-Key` instead of
applying twice. Rejected and conflicted change sets are **stored** (`status=rejected|conflicted`)
and returned as `400`/`409` with `details.issues` or `details.conflicts`.

Read surfaces are projections, never a second write path:

- **versions** — every applied change set freezes a version in the same transaction (manifest =
  `{componentId: revisionId}`, graph hash, parent). `GET …/versions/{v}` rebuilds the graph from
  the immutable revision documents; `diff?from=&to=` compares manifests (a rename is one changed
  component); `restore` creates a **proposal**, never an overwrite.
- **layout** — `GET|PUT …/layout` is last-write-wins on its own revision and per-user when
  `?mine=true`. It never bumps `graph_heads.revision` and never creates a version.
- **ui_schema** — `GET …/view` composes `DynamicComponent`s: `type` from the kind's `ui_hints.shape`,
  `resource` = catalog defaults ⊕ overrides ⊕ injected, `children` from `parent_id`, `ui` from the
  layout or the catalog default, `iconUrl` absolute.
- **realtime** — the API lifespan runs the outbox relay: rows → Redis channel `arch:{id}` →
  `WS /v1/ws`. A ticket from `POST /v1/ws/ticket` (60 s, signed) authorises one architecture, so the
  gateway never resolves tenancy itself. Delivery is at-least-once; dedupe by envelope `id`.

## Data and migrations

- PostgreSQL 17 with **pgvector**. Migrations: `0001_enable_pgvector` and
  `0002_initial_schema` — **73 tables in 13 module schemas**, PKs and indexes only (no FKs, CHECKs,
  triggers, functions or server defaults). Application services enforce relationships, tenancy and
  invariants.
- Each module owns one Postgres schema and is the only code that reads/writes it. There is no
  cross-module SQL; exchange IDs through inbound ports.
- UUIDv7 primary keys; public IDs are prefixed ULIDs. JSONB carries configs/documents; columns
  carry anything queried/joined. Graph snapshots live in S3; versions store pointer + hash.
- Full reference: [`docs/data-model.md`](docs/data-model.md) and
  [`docs/data-model-reference.md`](docs/data-model-reference.md).

See [`migrations/README.md`](migrations/README.md).

## Tests and quality gates

```bash
uv run pytest                 # data layer, DB rules, health, imports
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run lint-imports
```

or `make test` / `make lint`. Current tests are infra-free: `create_app` is built without the
lifespan, so no Postgres/Redis/Temporal is required. The architecture test runs `lint-imports`.

Every module will add domain unit tests, application/service tests with fake ports, API contract
tests, repository/integration tests, adapter/tool contracts, property tests (DSL round-trip,
change-set atomicity), and golden-repo importer/exporter tests. CI must fail on generated HCL
that does not validate, a data-losing change set, a cross-tenant failure, a secret in a fixture,
or an architecture-contract violation. See [`tests/README.md`](tests/README.md).

## Current status and next steps

| Area | State |
| --- | --- |
| App factory, settings, logging, errors, CORS, health/ready | **implemented** |
| Postgres engine/session, Redis, Temporal client/worker | **implemented (connection only)** |
| Module registry + routers (`catalog` icons live; rest empty) | **implemented** |
| import-linter contracts | **implemented** |
| Data layer: 73 tables / 13 schemas (migration `0002`) | **implemented** |
| Module entities, ORM rows, mappers | **implemented** |
| Module repositories, application services, routes | **stubs** (catalog icons read path exists) |
| Catalog: 67 kinds (64 generated + 2 logical containers + `generic`), generated from the Terraform provider schema | **implemented** (`make seed-catalog`) |
| Auth/RBAC/tokens (dev JWT, API tokens, roles/scopes, tenant guards) | **implemented** |
| Events/outbox, WebSocket, S3, LLM clients | **stubs** |
| Business workflows | **none** (only `SystemPingWorkflow`) |

Recommended order: warehouse repositories + change-set pipeline → versions + snapshots → DSL →
Terraform import/export → evidence → GitHub loop → MCP/agents. Do not build UI endpoints on an
unvalidated write path.

First engineering tasks:

1. Decide the open contract questions in
   [`docs/architecture.md#15-decisions-to-record-as-adrs`](docs/architecture.md#15-decisions-to-record-as-adrs)
   (kind naming, edge intents, auth provider, version transaction boundary, catalog storage).
2. Implement `warehouse` repositories and the atomic change-set pipeline (provenance, idempotency,
   conflicts) on top of the existing data layer.
3. Implement `versions` + S3 snapshots.
4. Implement the first real `/v1` routes for warehouse/versions.

## Documentation

| Document | Contents |
| --- | --- |
| [`docs/architecture.md`](docs/architecture.md) | Runtime, request/write/sync flows, module graph, data ownership, security, invariants, open decisions |
| [`docs/data-model.md`](docs/data-model.md) | 73-table schema, UUIDv7/no-FK conventions, graph storage, module ownership |
| [`../docs/backend-architecture-design.md`](../docs/backend-architecture-design.md) | Visual design guide + 13-page draw.io architecture |
| [`../docs/octopoda-backend-architecture.drawio`](../docs/octopoda-backend-architecture.drawio) | Editable architecture/workflow/infra diagram |
| [`../docs/octopoda-backend-architecture-preview.png`](../docs/octopoda-backend-architecture-preview.png) | Contact-sheet preview of all 13 pages |
| [`docs/running.md`](docs/running.md) | Compose, ports, migrations, local dev, reset, prod-like run, troubleshooting |
| [`docs/contributing.md`](docs/contributing.md) | Layer rules, new module/use case/route, tests, PR checklist |
| [`docs/README.md`](docs/README.md) | Backend docs index |
| [`app/modules/README.md`](app/modules/README.md) | Module template, dependency map, collaboration rules |
| [`app/modules/<name>/README.md`](app/modules/README.md) | Per-module responsibilities, boundaries, API, data, tests |

Special contracts: [change sets](app/modules/warehouse/domain/change_set/README.md) ·
[agent graph](app/modules/agents/graph/README.md) ·
[normalizers](app/modules/evidence/application/normalizers/README.md) ·
[catalog definitions](app/modules/catalog/definitions/README.md) ·
[adapter manifests](app/modules/sync/manifests/README.md) ·
[HCL templates](app/modules/terraform/templates/README.md).

## Working agreements

- Read this README → [architecture](docs/architecture.md) →
  [module contract](app/modules/README.md) → the module README → the product contract.
- **Never write the graph outside the warehouse.** Importers, agents and routes submit change
  sets.
- **Never add a cloud credential field or an apply tool.** Product invariant.
- **One use case per application method.** Keep HTTP/SQL/workflow concerns in their layers.
- **Update docs with the contract** in the same PR: endpoints, tables, events, tools, workflows.
- Assign module owners in `CODEOWNERS`; until then, the module README is the review checklist.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Compose `!reset` error | Compose < 2.24; upgrade |
| `/ready` 503 | Check `docker compose ps` and the failing dependency's logs |
| Temporal namespace errors | `docker compose up -d temporal temporal-namespace`; check logs |
| Application tables missing | Run `make migrate`; `0002_initial_schema` creates the 73 tables |
| Postgres init did not run | Volume already initialized; `docker compose down -v` |
| Port conflict | Change `*_PORT` in `.env` |

Full list: [`docs/running.md#12-common-problems`](docs/running.md#12-common-problems).

## Docker image

`Dockerfile` is multi-stage. `builder` caches dependencies with uv; `dev` adds hot reload and dev
deps; `runtime` is a slim, non-root image with only the venv and code. Compose uses `dev`; the
prod override uses `runtime` with no bind mounts.
