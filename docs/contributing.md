# Contributing to the backend

This guide is for engineers adding code to `octopoda-backend`. It assumes you have read the
[backend overview](../README.md), [architecture](architecture.md) and
[module contract](../app/modules/README.md).

> **Current state:** the modules are scaffolds. There is no business logic yet, so “add a use
> case” means “create the first real implementation in this layer”, not “extend an existing
> one”. Follow the module README as the design contract.

## 1. Read order

1. [`../README.md`](../README.md) — what the backend is, what it does not do.
2. [`architecture.md`](architecture.md) — runtime, write path, module graph, invariants.
3. [`../app/modules/README.md`](../app/modules/README.md) — layer template and boundary rules.
4. The README of the module you are changing.
5. The relevant product contract:
   [08 sync contracts](../../docs/product_context/08-architecture-sync-contracts.md),
   [API structures](../../docs/product_context/api-data-structure.md), or
   [PRD requirements](../../docs/product_context/06-prd-v3.md).

If the code and the module README disagree, resolve it in the PR: fix the code or fix the
doc. Do not leave a known false statement.

## 2. Non-negotiable rules

### Product invariants

- **The server is the only writer.** Browsers, CLI, importers and agents submit change sets;
  only the warehouse applies them. No route writes graph tables directly.
- **No cloud credentials.** Never add a field, env var, DB column, log line or test fixture
  containing AWS/GCP/Azure keys. No control-plane code may call a cloud write API.
- **No apply.** No `terraform apply`, cloud mutation or MCP apply tool. Proposals only.
- **Versions are immutable.** Restore creates a proposal; it never overwrites the head.
- **Layout is presentation.** A layout change must not bump the graph revision or create a
  version.
- **No silent loss.** Unknown kinds, partial imports, duplicate webhooks and failed adapters
  are preserved, flagged and recoverable.

### Code boundaries

- `domain/` imports only the standard library, pure domain code and its own Protocols. It must
  **not** import FastAPI, SQLAlchemy, Temporal, LangGraph, OpenAI, Redis, boto3 or `app.core`.
- `application/` orchestrates domain objects and ports. No HTTP, ORM or workflow decorators.
- `infrastructure/` is the only place with SQLAlchemy models, repository implementations and
  external SDK clients.
- `adapters/` is the only place allowed to import **another module's** `ports/inbound.py`.
- `module.py` is the composition root. It may import its own layers to wire them; it must not
  contain business logic.
- `app/core/` and `app/shared/` must not import `app.modules.*`.
- No module imports another module's `domain`, `application`, `infrastructure` or
  `repositories`. If you need data, define an outbound port and an adapter.

These rules are enforced by `import-linter`:

```bash
uv run lint-imports
```

The contracts live in [`../pyproject.toml`](../pyproject.toml):

- modules are independent (only adapters may cross via inbound ports),
- layering inside each module,
- domain purity,
- shared kernel does not depend on modules.

If a contract fails, fix the dependency; do not add an ignore unless the architecture is
deliberately changing. An ignore needs an ADR and a comment in the config.

## 3. Adding a new module

Only add a module when there is a real bounded context with its own data and language. Most
work should extend an existing module.

Checklist:

1. **Create the folder** `app/modules/<name>/` with the standard layout:
   ```
   __init__.py
   module.py
   api/{__init__,dependencies,router,schemas}.py
   application/{__init__,commands,queries,dto,services}.py
   domain/{__init__,entities,value_objects,events,exceptions,repositories}.py
   ports/{__init__,inbound,outbound}.py
   infrastructure/{__init__,models,mappers,repositories}.py
   adapters/__init__.py
   ```
   Add `workflows/{__init__,workflows,activities}.py` only if the module has durable jobs.
2. **Implement `module.py`**:
   ```python
   from app.core.module_registry import ModuleSpec
   from app.modules.<name>.api.router import router

   MODULE = ModuleSpec(
       name="<name>",
       router=router,
       workflows=(),     # Temporal workflow classes
       activities=(),    # Temporal activities
   )
   ```
3. **Register it in `app/core/module_registry.py`** (`MODULE_NAMES`).
4. **Add it to both import-linter contracts** in `pyproject.toml`:
   - the independence `modules` list,
   - the layered architecture `containers` list.
5. **Write the module README** using an existing one as the template: purpose,
   responsibilities, non-responsibilities, domain model, folder map, ports, use cases, planned
   API, data ownership, events/workflows, dependencies, invariants, tests, open questions.
6. **Add tests**: at minimum a unit test for the first domain rule and an architecture test
   (the existing contract test covers registration, but add a smoke test for the module's
   public port).
7. **Add the module to the module map** in `../README.md`, `../app/modules/README.md` and
   `docs/architecture.md` if the dependency graph changes.

A module that is registered but has no routes must still import cleanly and pass
`lint-imports`.

## 4. Adding a use case

A use case is one business action with one public method on an application service.

### Step 1 — domain first

Write or extend the domain entity/value object and its invariants. Keep it pure.

```python
# domain/entities.py (illustrative)
@dataclass
class Widget:
    id: str
    name: str
    lifecycle: Lifecycle = Lifecycle.ACTIVE

    def rename(self, new_name: str) -> None:
        if not new_name.strip():
            raise InvalidWidgetName("name must not be blank")
        self.name = new_name
```

Domain exceptions carry stable codes and map to the API envelope at the edge:

```python
class InvalidWidgetName(WidgetError):
    code = "OCTO_WIDGET_400_INVALID_NAME"
    status_code = 400
```

### Step 2 — ports

Define what the use case needs from persistence or another module in `ports/outbound.py`:

```python
class WidgetRepository(Protocol):
    async def get(self, widget_id: str) -> Widget | None: ...
    async def save(self, widget: Widget) -> None: ...
```

If another module must call this use case, put a narrow facade + DTOs in
`ports/inbound.py`. Never expose ORM models or internal entities.

### Step 3 — application service

One public method per use case. Own the transaction boundary for this use case.

```python
class WidgetService:
    def __init__(self, widgets: WidgetRepository, uow: UnitOfWork) -> None: ...

    async def rename(self, command: RenameWidget) -> WidgetDTO:
        widget = await self.widgets.get(command.widget_id)
        if widget is None:
            raise NotFoundError("widget not found")
        widget.rename(command.name)
        async with self.uow:
            await self.widgets.save(widget)
        return WidgetDTO.from_domain(widget)
```

- Commands for writes, queries for reads, DTOs for outputs.
- Do not return ORM objects or FastAPI response models from the application layer.
- Do not catch broad exceptions except at explicit boundaries; let the error handler map them.
- Use `app.core.errors.OctopodaError` subclasses for expected failures.

### Step 4 — infrastructure

- Add the SQLAlchemy model in `infrastructure/models.py`, using `app.core.db.base.Base`.
- Map ORM ↔ domain in `infrastructure/mappers.py`. Do not leak ORM attributes into domain.
- Implement the repository in `infrastructure/repositories.py`.
- Add a migration (see §5).

### Step 5 — API

- Add Pydantic request/response models in `api/schemas.py` with camelCase aliases.
- Wire the service in `api/dependencies.py`.
- Add the route in `api/router.py`; keep the handler thin: parse, call, return.
- Add `Idempotency-Key` handling for POSTs that start work.
- Enforce auth/scope in the dependency, not in the handler body.

```python
router = APIRouter(prefix="/widgets", tags=["widgets"])


@router.post("", status_code=201, response_model=WidgetOut)
async def create_widget(
    body: WidgetIn,
    service: WidgetService = Depends(get_widget_service),
) -> WidgetOut:
    dto = await service.create(CreateWidget(name=body.name))
    return WidgetOut.model_validate(dto)
```

### Step 6 — tests

- Domain rule tests (no mocks, no I/O).
- Application service tests with fake repositories/ports.
- Repository/integration test against Postgres with a transaction rollback.
- API contract test (status codes, camelCase, error envelope, tenant scope).
- If the use case crosses modules, a contract test for the inbound port.

## 5. Persistence and migrations

- One `Base` for the whole app: `app/core/db/base.py`; one Alembic chain.
- Models live in `app/modules/<module>/infrastructure/models.py`.
- `migrations/env.py` imports every module listed in `MODULE_NAMES`; add your module there or
  Alembic will not see the model.
- Use timezone-aware UTC timestamps, UUIDv7 PKs, public prefixed IDs, JSONB for documents.
  **No foreign keys, CHECK constraints, triggers, functions, RLS or server defaults**: services
  enforce relationships, enums and invariants. Unique indexes are the exception for race-free
  guarantees (idempotency, live handle, membership, content hash).
- Keep tenant columns (`org_id`, `project_id`, `architecture_id`) on every tenant table and
  index them for scoped queries.
- Do not query another module's tables. Read through its inbound port or build a read model.
- Create a revision:
  ```bash
  make revision m="add widget table"
  # review migrations/versions/<revision>.py
  make migrate
  ```
- Review autogenerate output for indexes, nullability, server defaults, data migrations and
  downgrade correctness. Never edit an applied revision; add a new one.
- Add a repository test that applies migrations to a clean database.

See [`../migrations/README.md`](../migrations/README.md).

## 6. Workflows and long-running work

Use Temporal when work is long, retryable, external or must survive a restart.

- Define workflows in `workflows/workflows.py` (deterministic: no I/O, no clock, no random).
- Put side effects in `workflows/activities.py`.
- Register the classes/functions in `module.py` via `ModuleSpec(workflows=..., activities=...)`.
- Use the job/run/change-set ID as the Temporal workflow ID so retries and status lookups are
  stable.
- Make activities idempotent; pass an explicit idempotency key.
- Configure timeouts and retry policies explicitly. Do not rely on defaults for production
  jobs.
- Return `202` + a job resource from the API; stream progress over WebSocket.
- Never use `asyncio.create_task` for work that must survive the request.

The worker entrypoint is [`../app/worker/main.py`](../app/worker/main.py); currently it only
registers the system ping workflow.

## 7. API conventions

| Rule | Detail |
| --- | --- |
| Base path | `/v1`; resource paths scoped by org/project/architecture |
| Casing | camelCase JSON at the edge, snake_case Python (Pydantic aliases) |
| IDs | `app.core.ids.new_id(IdPrefix.X)` → `org_…`, `prj_…`, `arc_…`, `cmp_…`, `edg_…`, `cs_…`, `ver_…`, `evd_…` |
| Timestamps | ISO-8601 UTC with `Z` |
| Money | integer cents + currency code |
| Pagination | cursor: `{ "data": [...], "nextCursor": ... }` |
| Idempotency | `Idempotency-Key` on every POST that starts work; 24 h retention target |
| Concurrency | change sets carry `baseRevision`; stale base → `409` with conflicting paths |
| Long work | `202` + job/run resource; progress over WebSocket |
| Errors | `{ "error": { code, message, paths, retryable, details } }`; add `requestId` |
| Auth | Bearer JWT for people, scoped token for machines; tenant from path + principal |
| No secrets | Never return tokens after creation, never log them |

HTTP-specific code belongs in `app/api/` or the module's `api/` layer. Do not put status codes,
`Request` objects or `HTTPException` in the domain or application layer.

## 8. Testing requirements

Every PR should add or update tests for the invariant it touches.

| Layer | What to test | Tools |
| --- | --- | --- |
| Domain | invariants, state transitions, value objects | plain pytest, no async needed |
| Application | use-case orchestration, error paths, idempotency | pytest + fake ports |
| Infrastructure | mappings, queries, transactions, migrations | pytest-asyncio + Postgres |
| API | status codes, schemas, auth, tenant scope, error envelope | `TestClient`/`httpx` |
| Contracts | inbound ports, adapter manifests, MCP tools | pytest + fixtures |
| Architecture | import contracts | `tests/architecture/test_import_rules.py` |
| Property | DSL round-trip, change-set atomicity, layout | Hypothesis (add when needed) |
| Golden repos | importer/exporter fidelity | fixture repos + plan.json |

Guidelines:

- No network or real cloud in unit tests. Fake the port, not the domain.
- Tests must be deterministic; freeze time/IDs when behaviour depends on them.
- Use factory helpers for domain objects; avoid 20-line setup in every test.
- A bug fix needs a regression test that fails before the fix.
- Do not weaken `mypy` or `ruff` to make a test pass; use a narrow `# noqa` with a reason.
- CI must fail on a cross-tenant test failure, a secret in a fixture, a broken migration or a
  generated HCL that does not validate.

See [`../tests/README.md`](../tests/README.md).

## 9. Code style and conventions

- Python 3.13, 4-space indent, line length 110 (Ruff).
- Type annotations everywhere public; `mypy --strict` for `app`.
- Async by default in API/application/infrastructure; use `async def` and `await`.
- Use `structlog` (`get_logger(__name__)`) with key-value context, not f-strings.
- Avoid broad `except Exception`; when used at a boundary, add `# noqa: BLE001` and log context.
- Prefer `dataclass(frozen=True, slots=True)` for value objects and `StrEnum` for enums.
- Use `Protocol` for ports and repository interfaces.
- Keep functions small and side effects at the edges.
- No mutable module-level state except the initialized clients in `app/core` (engine, Redis,
  Temporal). Prefer dependency injection for testability.
- No `print`; use the logger.
- No secrets, tokens or customer identifiers in logs, fixtures or docs.

Run before pushing:

```bash
make format
make lint
make test
```

## 10. Documentation requirements

Every code PR updates the documentation it invalidates:

- New/changed endpoint, table, event, workflow or tool → the module README.
- New module or changed dependency → `../app/modules/README.md`, `../README.md` and
  `architecture.md` if the graph changes.
- New environment variable → `.env.example`, `README.md` configuration table and `running.md`.
- New migration workflow → `migrations/README.md` if it changes developer steps.
- New operational command → `Makefile`, `running.md`.
- New architectural decision → an ADR and the open-decisions table in `architecture.md`.

README status must remain truthful: use **implemented**, **wired**, **scaffold** or
**planned**. Never describe planned behaviour as if it exists.

## 11. PR checklist

Copy this into the pull request:

```markdown
## What
- [ ] One-sentence summary

## Why
- [ ] Requirement / invariant / bug reference

## Boundaries
- [ ] No cross-module imports (adapters + inbound ports only)
- [ ] No graph write outside the warehouse
- [ ] No cloud credentials / apply tools
- [ ] Tenant scope on every query
- [ ] Domain layer still pure

## Data
- [ ] Models + migration (reviewed, reversible)
- [ ] No cross-module table access
- [ ] Idempotency/concurrency handled

## API
- [ ] camelCase schemas + stable error codes
- [ ] Auth/scope enforced
- [ ] OpenAPI updated / `make openapi` run if the contract changed

## Tests
- [ ] Unit
- [ ] Integration (if persistence)
- [ ] Contract (if ports/tools)
- [ ] Architecture (`uv run lint-imports`)

## Docs
- [ ] Module README updated
- [ ] Root/module docs updated if the contract changed
```

## 12. Local workflow

```bash
# start infra
docker compose up -d postgres redis temporal temporal-namespace

# install and migrate
uv sync
uv run alembic upgrade head

# run API and worker in separate terminals
uv run uvicorn app.main:app --reload
uv run python -m app.worker.main

# before pushing
make format
make lint
make test
```

For Docker-based development and troubleshooting, see [`running.md`](running.md).

## 13. When in doubt

Ask these questions before writing code:

1. **Which module owns this data?** If the answer is “two”, the boundary is wrong.
2. **Is this a change set?** If it changes the graph, it must be.
3. **Does this need to survive a restart?** If yes, it is a Temporal workflow, not a task.
4. **Can a client or agent write this directly?** It must not; they propose.
5. **Does this touch a cloud account?** Then it does not belong in this backend.
6. **What happens on conflict, replay or partial failure?** If the answer is “it disappears”,
   redesign it.

When an answer is not in the product contract, record the decision as an ADR and link it from
[`architecture.md`](architecture.md#15-decisions-to-record-as-adrs).
