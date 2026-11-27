# `app/core/` — shared kernel

`app/core/` holds **cross-cutting infrastructure** used by every module: configuration,
logging, errors, IDs, module registry, database engine, Redis, Temporal, events, realtime,
object storage, LLM clients and security primitives.

It is a **shared kernel, not a business layer**. It must not import `app.modules.*`, and it
must not contain architecture rules (those live in `app/modules/warehouse/domain`). Domain
layers are forbidden from importing `app.core` at all, to keep the domain pure.

> **Status:** config, logging, errors, IDs, module registry, DB engine/session, Redis and
> Temporal wiring are implemented. Events, outbox, realtime, S3, LLM clients, security and the
> Unit of Work are stubs.

## Package map

| Path | Responsibility | Status |
| --- | --- | --- |
| `config.py` | Typed settings from env / `.env` | implemented |
| `logging.py` | structlog configuration; JSON vs console | implemented |
| `errors.py` | `OctopodaError`, common subclasses, error envelope handlers | implemented |
| `ids.py` | Prefixed, sortable ULIDs | implemented |
| `module_registry.py` | `ModuleSpec`, `MODULE_NAMES`, cached `load_modules()` | implemented |
| `db/base.py` | SQLAlchemy `Base` + naming conventions | implemented |
| `db/session.py` | Async engine, session factory, `get_session`, `ping_database` | implemented |
| `db/mixins.py` | Common ORM mixins (timestamps, tenant) | stub |
| `db/unit_of_work.py` | Atomic change-set application boundary | stub |
| `cache/redis.py` | Redis client init/get/close | implemented |
| `temporal/client.py` | Temporal client factory | implemented |
| `temporal/registry.py` | Collect workflows/activities from every module | implemented |
| `temporal/worker.py` | Build the Temporal worker | implemented |
| `temporal/system.py` | `SystemPingWorkflow` + `ping_activity` | implemented |
| `events/bus.py` | In-process domain event bus | stub |
| `events/envelope.py` | Event envelope `{id,type,ts,architectureId,revision,payload}` | stub |
| `events/outbox.py` | Transactional outbox writer/relay | stub |
| `realtime/gateway.py` | WebSocket gateway endpoint | stub |
| `realtime/ws_manager.py` | Connection manager per architecture | stub |
| `storage/s3.py` | S3 client (LocalStack locally) | stub |
| `llm/openai_client.py` | OpenAI client factory | stub |
| `llm/bedrock_client.py` | Amazon Bedrock client factory | stub |
| `security.py` | Authentication, tokens, scopes | stub |

## Rules

1. **No business logic.** If it names a component, change set, version or evidence, it belongs
   in a module.
2. **No module imports.** `app/core` must not import `app.modules.*`; the shared kernel cannot
   depend on its consumers.
3. **Domain isolation.** `app.modules.*.domain` must not import `app.core` (enforced by
   `import-linter`). Domain code uses standard library types and its own Protocols.
4. **One instance per process.** DB engine, session factory, Redis client and Temporal client
   are process-level singletons initialized in the FastAPI lifespan or worker startup. Do not
   create duplicates in modules.
5. **Cheap imports.** No I/O at import time. Clients are created in `init_*` functions or
   lazily on first use.
6. **Testability.** Functions accept `Settings`/clients where practical; the engine/session
   globals are an exception for FastAPI dependency injection. Tests can call `create_app`
   without the lifespan.
7. **No secrets in logs.** See §9.

## Configuration — `config.py`

`Settings` is a `pydantic-settings` model. It reads environment variables (case-insensitive)
and `.env` if present. `get_settings()` is `lru_cache`d; tests pass an explicit `Settings` to
`create_app` instead of mutating the global.

| Group | Fields |
| --- | --- |
| App | `app_name`, `environment`, `debug`, `log_level`, `log_json`, `api_prefix`, `cors_origins` |
| Postgres | `database_url`, `database_pool_size`, `database_echo` |
| Redis | `redis_url` |
| Temporal | `temporal_host`, `temporal_namespace`, `temporal_task_queue` |
| Object storage | `s3_endpoint_url`, `s3_bucket`, `aws_region` |
| LLM | `openai_api_key` |

`environment` is constrained to `local | test | staging | production`. Do not branch on the
environment when a capability flag or config value would be clearer.

Adding a setting:

1. Add a typed field with a safe default.
2. Add it to `.env.example`.
3. Document it in the root README configuration table and `docs/running.md` if operators set it.
4. Never add a cloud credential field. That is a product invariant.

## Logging — `logging.py`

- `configure_logging(settings)` is called once by `create_app` and by the worker.
- Local default: human-readable console renderer. Deployed: JSON (`LOG_JSON=true`).
- Uses `structlog` with context vars, ISO UTC time, stack info and exception formatting.
- Get a logger with `get_logger(__name__)`; log **key-value** pairs:
  ```python
  log.info("change_set.applied", architecture_id=arch_id, revision=rev, ops=len(ops))
  ```
- Bind request/change-set/workflow context with `structlog.contextvars.bind_contextvars` in
  middleware/dependencies when those are implemented.
- Never log tokens, secrets, raw plan values or full request bodies.

## Errors — `errors.py`

Stable envelope:

```json
{
  "error": {
    "code": "OCTO_WH_409_CONFLICT",
    "message": "Field /config/overrides/multi_az was changed by terraform at rev 42",
    "paths": ["/config/overrides/multi_az"],
    "retryable": false,
    "details": {}
  }
}
```

| Class | Status | Code |
| --- | --- | --- |
| `OctopodaError` | 400 | `OCTO_ERROR` |
| `NotFoundError` | 404 | `OCTO_NOT_FOUND` |
| `ConflictError` | 409 | `OCTO_WH_409_CONFLICT` |
| Request validation | 422 | `OCTO_VALIDATION_FAILED` |

Add domain-specific subclasses in the module's `domain/exceptions.py` (stable `OCTO_*` codes),
and map them at the API edge. Do not raise `HTTPException` from application/domain code.

**Gap:** the envelope does not yet include `requestId`. The API contract requires it; add a
request-ID middleware and include it before the first public route.

## IDs — `ids.py`

```python
from app.core.ids import IdPrefix, new_id

component_id = new_id(IdPrefix.COMPONENT)  # cmp_01J...
```

| Prefix | Entity |
| --- | --- |
| `org` | Organization |
| `usr` | User |
| `prj` | Project |
| `arc` | Architecture |
| `cmp` | Component |
| `edg` | Edge |
| `cs` | Change set |
| `ver` | Version |
| `evd` | Evidence |
| `tok` | Token (prefix, not a secret) |
| `job` | Job |

IDs are ULIDs encoded after a prefix: sortable, globally unique, URL-safe. They are **stable
identity**; human `handle`/`name` can change. Never expose a raw database sequence.

## Module registry — `module_registry.py`

```python
@dataclass(frozen=True)
class ModuleSpec:
    name: str
    router: APIRouter | None = None
    workflows: Sequence[type] = ()
    activities: Sequence[Callable[..., Any]] = ()
```

`MODULE_NAMES` is ordered; `load_modules()` imports `app.modules.<name>.module` and collects
`MODULE`. It is cached, so a broken module import fails startup/tests fast.

If you add a module, update:

1. `MODULE_NAMES` here,
2. `pyproject.toml` import-linter contracts,
3. `app/modules/<name>/module.py`.

See [`../../docs/contributing.md`](../../docs/contributing.md#3-adding-a-new-module).

## Database — `db/`

### `base.py`

One declarative `Base` for all modules with a deterministic naming convention:

| Constraint | Pattern |
| --- | --- |
| Index | `ix_%(column_0_label)s` |
| Unique | `uq_%(table_name)s_%(column_0_name)s` |
| Check | `ck_%(table_name)s_%(constraint_name)s` |
| Foreign key | `fk_%(column_0_name)s_%(referred_table_name)s` |
| Primary key | `pk_%(table_name)s` |

Migrations must use the same names so Alembic can diff reliably.

### `session.py`

The local Postgres image (`pgvector/pgvector:0.8.7-pg17-trixie`) includes pgvector, and the
baseline migration enables the `vector` extension. Use it only when a feature needs embeddings or
semantic retrieval; do not add vector columns speculatively.

- `init_engine(settings)` creates an `AsyncEngine` with `pool_pre_ping=True`, configured pool
  size and optional SQL echo.
- `get_session()` is a FastAPI dependency that yields an `AsyncSession` from the factory.
- `expire_on_commit=False` so returned objects remain usable after commit.
- `ping_database()` executes `SELECT 1` for `/ready`.
- Always use the shared session/Unit of Work; do not create engines in modules.

### `mixins.py` (stub)

Planned: `TimestampMixin` (`created_at`, `updated_at` UTC), `TenantMixin` (`org_id` indexed),
maybe `SoftDeleteMixin` (`deleted_at`). Use them consistently so queries cannot forget tenant
scoping.

### `unit_of_work.py` (stub)

The transaction boundary for a use case, especially change-set apply:

```python
async with uow:
    ...  # repository writes
    await uow.commit()
```

It should expose the session/repositories and roll back on exception. Cross-module transactions
are a design decision (see [architecture §15 D4](../../docs/architecture.md#15-decisions-to-record-as-adrs)).

## Cache / pub-sub — `cache/redis.py`

- `init_redis(settings)`, `get_redis()`, `close_redis()`.
- Redis is **disposable**: cache, short-lived tickets, pub/sub fan-out. It is never the source
  of truth for graph, versions, evidence or audit.
- Redis failure should degrade features (e.g. no cross-instance realtime fan-out), not corrupt
  state. `/ready` reports it, but do not build correctness on it.

## Temporal — `temporal/`

| File | Responsibility |
| --- | --- |
| `client.py` | `connect_temporal(settings)`, `get_temporal_client()`; best-effort API startup |
| `registry.py` | `collect_workflows()` / `collect_activities()` = system ping + each module's `ModuleSpec` |
| `worker.py` | Builds a `Worker` on `TEMPORAL_TASK_QUEUE` |
| `system.py` | `SystemPingWorkflow` + `ping_activity` to verify wiring |

Rules:

- Workflows deterministic; all I/O in activities.
- Activities idempotent; explicit IDs; explicit retry/timeouts.
- The API starts workflows; the worker executes them. Both read the same settings.
- The task queue is a deployment-level contract: API and worker must match.
- Do not register the same workflow/activity twice; `ModuleSpec` registration is exact.

The worker entrypoint is [`../worker/main.py`](../worker/main.py). See
[`../worker/README.md`](../worker/README.md).

## Events and outbox — `events/` (stub)

Planned target:

1. **Envelope** — `{id, type, ts, architectureId, revision, payload}`.
2. **Outbox** — write the event in the same transaction as the state change.
3. **Relay** — publish after commit (WebSocket, audit, consumers); retry safe.
4. **Consumers** — dedupe by event ID; order by server revision, not timestamps.

Do not publish events before commit or use `asyncio.create_task` for delivery. At-least-once
delivery is acceptable if consumers are idempotent.

## Realtime — `realtime/` (stub)

Planned: one WebSocket per client session, server-push only, channels scoped by
org/architecture/run/agent, short-lived ticket auth, per-channel sequence with replay, and
`resync.required` when the gap is too old. See
[`../../../docs/product_context/api-data-structure.md`](../../../docs/product_context/api-data-structure.md)
for the target protocol and event names.

The gateway should live in core as transport infrastructure; **event production belongs to the
module that owns the state change**. A module must not import the gateway directly if that
creates a dependency; publish through the event bus/outbox.

## Object storage — `storage/s3.py` (stub)

Planned client for version snapshots and run/export artifacts:

- Local: `S3_ENDPOINT_URL=http://localhost:4566`, bucket `octopoda-artifacts`.
- Private objects; short-lived signed URLs for downloads; no public buckets.
- Content-addressed or version-prefixed keys (`arc_.../ver_.../graph.json`).
- Immutable snapshot writes: write once, verify hash, never overwrite.
- AWS credentials are **not** configured here. LocalStack uses dummy credentials; production
  uses an instance/task role supplied by the platform, not a customer cloud key.

## LLM — `llm/` (stub)

Planned thin factories for the OpenAI and Amazon Bedrock clients used by the agent module.
Guidance:

- Keep provider-specific code behind a small interface; the agent should not import SDKs.
- Redact secrets/account IDs before any model call.
- Set explicit timeouts, retries and token budgets.
- Log model, token usage and latency — never prompts containing customer secrets.
- No credentials in code; read from the platform secret manager or environment.

## Security — `security.py` (stub)

Planned responsibilities:

- Resolve the bearer JWT (people) or project/API token (machines) to an `ActorContext`
  (`user`/`agent`/`ci`, org, roles, scopes, project limits).
- Hash and verify API tokens (secret shown once); enforce expiry/revocation.
- Enforce RBAC (`owner`, `admin`, `engineer`, `viewer`) and token scopes server-side.
- Provide FastAPI dependencies for `require_scope`, `require_role`, tenant scope.
- Enforce cross-tenant 404 behavior.
- Never accept cloud credentials.

Until this is implemented, there is **no authentication**: do not deploy the API publicly.

## Testing the shared kernel

- Unit-test config parsing and error mapping without infrastructure.
- Test `ping_database`/`/ready` with a real Postgres in integration tests.
- Test Temporal registry composition without connecting (build the worker against a fake
  client or inspect the collected sequences).
- Keep core tests fast; the existing suite avoids lifespan and external services.

## Related

- [Application package](../README.md)
- [Module contract](../modules/README.md)
- [Architecture](../../docs/architecture.md)
- [Running/Docker](../../docs/running.md)
- [Contributing](../../docs/contributing.md)
