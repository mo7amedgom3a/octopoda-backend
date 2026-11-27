# `app/` — application package

The Python application. It contains one FastAPI app factory, one Temporal worker entrypoint,
the shared kernel, and 15 bounded-context modules.

> **Status:** the package boots and wires all modules, but module business logic and routes are
> scaffolds. See the [backend overview](../README.md#current-status-and-next-steps).

## Package map

| Path | Purpose | README |
| --- | --- | --- |
| `main.py` | FastAPI factory (`create_app`), lifespan, middleware, router mounting, ASGI `app` | this file |
| `api/` | Cross-cutting HTTP layer: `/v1` aggregation, `/health`, `/ready`, shared dependencies | [api](api/README.md) |
| `core/` | Shared kernel: settings, logging, errors, IDs, module registry, DB, Redis, Temporal, events, storage, LLM, security | [core](core/README.md) |
| `modules/` | 15 bounded contexts, one folder each | [modules](modules/README.md) |
| `shared/` | Tiny base building blocks (`Entity`, `ValueObject`, `Result`, pagination) | [shared](shared/README.md) |
| `worker/` | Temporal worker entrypoint (`python -m app.worker.main`) | [worker](worker/README.md) |

## Boot sequence

```mermaid
sequenceDiagram
    autonumber
    participant U as Uvicorn / test
    participant M as app.main
    participant R as app.api.router
    participant G as core.module_registry
    participant Mod as 15 module.py files
    participant L as lifespan

    U->>M: import app.main → create_app()
    M->>M: get_settings(), configure_logging()
    M->>M: FastAPI(...), CORS, exception handlers
    M->>R: build_api_router(settings.api_prefix)
    R->>G: load_modules()
    G->>Mod: import app.modules.<name>.module
    Mod-->>G: ModuleSpec(name, router, workflows, activities)
    G-->>R: tuple[ModuleSpec, ...] (cached)
    R->>R: include each router under /v1
    M->>M: include /health, /ready
    U->>L: lifespan startup
    L->>L: init_engine(), init_redis(), connect_temporal()
    Note over L: Temporal failure is logged, not fatal
```

### `main.py`

- `create_app(settings: Settings | None = None)` builds an app; tests use this with
  `Settings(environment="test")` and no lifespan.
- `app = create_app()` is the ASGI entrypoint for Uvicorn.
- CORS is configured from `settings.cors_origins`.
- Exception handlers produce the stable error envelope (see `core/errors.py`).
- `/health` and `/ready` are mounted at the root, **not** under `/v1`, because probes are
  infrastructure concerns, not product API.
- Module routers are mounted under `settings.api_prefix` (default `/v1`).

### Lifespan

Startup:

1. `init_engine(settings)` — creates the async engine and session factory.
2. `init_redis(settings)` — creates the Redis client.
3. `connect_temporal(settings)` — best effort. The API stays up if Temporal is unavailable;
   `/ready` reports it as down. This avoids a boot crash loop while Temporal recovers.

Shutdown:

1. close Redis;
2. dispose the database engine.

Any resource used by many modules (DB engine, Redis, Temporal client) lives in `app/core` and
is initialized here. Do not create a second engine or client inside a module.

## Directory conventions

```
app/
├── main.py
├── api/
│   ├── router.py          # /v1 aggregation over ModuleSpec routers
│   ├── health.py          # /health, /ready
│   └── deps.py            # shared dependencies (stub)
├── core/
│   ├── config.py          # pydantic-settings
│   ├── logging.py         # structlog
│   ├── errors.py          # OctopodaError + envelope
│   ├── ids.py             # prefixed ULIDs
│   ├── module_registry.py # MODULE_NAMES + ModuleSpec + load_modules()
│   ├── db/                # Base, mixins, engine/session, Unit of Work (stub)
│   ├── cache/redis.py     # Redis client
│   ├── temporal/          # client, worker, registry, system ping
│   ├── events/            # domain event bus/envelope/outbox (stubs)
│   ├── realtime/          # WebSocket gateway/manager (stubs)
│   ├── storage/s3.py      # S3 client (stub)
│   └── llm/               # OpenAI/Bedrock clients (stubs)
├── modules/
│   └── <name>/            # api, application, domain, ports, infrastructure, adapters, workflows
├── shared/                # base primitives only
└── worker/main.py         # Temporal worker
```

## Module registration

`app/core/module_registry.py` is the single source of module order:

```python
MODULE_NAMES = (
    "identity",
    "projects",
    "catalog",
    "warehouse",
    "layout",
    "versions",
    "dsl",
    "terraform",
    "evidence",
    "sync",
    "git_integration",
    "agents",
    "mcp",
    "ui_schema",
    "audit",
)
```

For each name, `load_modules()` imports `app.modules.<name>.module` and collects `MODULE`
(a `ModuleSpec`). The result is cached.

`ModuleSpec` has four fields:

| Field | Used by | Notes |
| --- | --- | --- |
| `name` | registry/tests | Must match the folder and `MODULE_NAMES` |
| `router` | API | `None` allowed for a module with no HTTP surface |
| `workflows` | Temporal worker | Workflow classes (deterministic) |
| `activities` | Temporal worker | Activity functions (side effects) |

Adding a module requires edits in three places; see
[`docs/contributing.md`](../docs/contributing.md#3-adding-a-new-module).

## Routing rules

- The API owns only cross-cutting routes in `app/api/` (`/health`, `/ready`, later `/v1/me` if
  it is not identity-owned).
- Every product route lives in a module's `api/router.py`, with `tags`, response models and
  dependencies. The module router must not repeat the `/v1` prefix; the aggregator adds it.
- OpenAPI is generated by FastAPI from the routers. Export it for the frontend:
  ```bash
  make openapi          # writes openapi.json
  ```
- Long-running operations return `202` and expose a job/run resource. They do not block the
  request.
- WebSocket endpoints, when added, belong in the module that owns the channel (or in
  `core/realtime` for infrastructure only). The current gateway is a stub.

## Testing the app shell

`tests/conftest.py` builds the app without the lifespan:

```python
app = create_app(Settings(environment="test"))
yield TestClient(app)
```

That keeps unit tests free of Postgres/Redis/Temporal. Integration tests should opt in to
infrastructure explicitly. See [`../tests/README.md`](../tests/README.md).

## What not to put here

- Business rules (they belong in a module's `domain/`).
- SQL or external SDK calls (they belong in `infrastructure/`).
- Per-module schemas (they belong in the module's `api/schemas.py`).
- A second module registry or dynamic import side effects.
- Global mutable state beyond the initialized infrastructure clients.

## Related

- [Core shared kernel](core/README.md)
- [Module contract](modules/README.md)
- [HTTP layer](api/README.md)
- [Shared primitives](shared/README.md)
- [Worker](worker/README.md)
- [Architecture](../docs/architecture.md)
