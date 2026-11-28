# `app/api/` — cross-cutting HTTP layer

This package owns the **HTTP shell**, not product endpoints:

- the `/v1` router aggregation over module routers,
- root liveness/readiness probes,
- shared FastAPI dependencies (session, actor, tenant scope, idempotency) — currently a stub.

Every product route lives in `app/modules/<module>/api/router.py`. Do not add product
resources here.

> **Status (28 Nov 2026):** `router.py`, `health.py` and `deps.py` are implemented. The auth chain
> (bearer → `Principal` → tenant-scoped `ActorContext`), the catalog port, the write unit of work
> and the flat-resource contexts for projects/architectures are live; identity, catalog and
> projects routes use them.

## Files

| File | Responsibility | Status |
| --- | --- | --- |
| `router.py` | Build an `APIRouter(prefix=/v1)` and include every `ModuleSpec.router` | implemented |
| `health.py` | `GET /health` (liveness) and `GET /ready` (Postgres/Redis/Temporal) | implemented |
| `deps.py` | Shared dependencies: auth chain, tenant scope, module ports, write unit of work | implemented |
| `__init__.py` | Package docstring | — |

## Router aggregation

```python
# app/api/router.py
def build_api_router(prefix: str) -> APIRouter:
    api = APIRouter(prefix=prefix)
    for spec in load_modules():
        if spec.router is not None:
            api.include_router(spec.router)
    return api
```

Consequences:

- A module router must not include `/v1`; it defines its own path, tags and dependencies.
- Route order is `MODULE_NAMES` order. If two modules define the same path, the first wins
  silently at Starlette level — **do not do that**. Path ownership is documented in
  [`../modules/README.md#9-api-ownership`](../modules/README.md#9-api-ownership).
- A module with no HTTP surface returns `None` for `router`; it can still contribute workflows
  and activities.
- The router is built once per app. Tests using `create_app` get a fresh registry-cached set.

### Module routers and the composition root

`app/api/deps.py` is the **composition root**: it is the only place that imports module internals to
wire them into protocols (the auth chain from `identity`, `CatalogPort` from `catalog`). Module
routers depend on it (`from app.api.deps import OrgContext`), which is why
`pyproject.toml` allows one extra edge in the import contract:

```toml
"app.modules.*.api.** -> app.api.deps"
```

Modules still never import another module; all cross-module wiring stays in this file.

### Adding a route

Add it in the owning module:

```python
# app/modules/warehouse/api/router.py
router = APIRouter(prefix="/orgs/{org_id}/architectures", tags=["warehouse"])

@router.get("/{architecture_id}/graph", response_model=GraphOut)
async def get_graph(...): ...
```

Then export the contract:

```bash
make openapi     # openapi.json consumed by the frontend codegen
```

## Health and readiness

### `GET /health`

Liveness only. Returns `200 {"status":"ok"}` whenever the process can serve HTTP. It does not
check dependencies — a failing dependency must not cause the orchestrator to kill an otherwise
healthy process.

### `GET /ready`

Readiness. Checks:

| Dependency | Check | Failure display |
| --- | --- | --- |
| Postgres | `SELECT 1` via `ping_database()` | `database: "error: <ClassName>"` |
| Redis | `PING` | `redis: "error: <ClassName>"` |
| Temporal | `service_client.check_health()` | `temporal: "error: not connected"` / error class |

Returns `200` when all are `ok`; otherwise `503`:

```json
{
  "status": "degraded",
  "checks": {
    "database": "ok",
    "redis": "ok",
    "temporal": "error: not connected"
  }
}
```

Notes:

- Temporal connection failure at boot is logged, not fatal. The API remains available; readiness
  reports it. Endpoints that start workflows must fail closed with a clear error.
- `/ready` catches `Exception` at the boundary (`# noqa: BLE001`) so a dependency error becomes a
  status report, not a 500.
- The Docker `api` healthcheck uses `/health`; production readiness probes should use `/ready`.
- Both probes are mounted at the root, not under `/v1`.

## Error envelope

`app/core/errors.py` installs handlers for `OctopodaError` and `RequestValidationError`:

```json
{
  "error": {
    "code": "OCTO_WH_409_CONFLICT",
    "message": "Stale base revision",
    "paths": ["/ops/2"],
    "retryable": false,
    "details": { "currentRevision": 43 }
  }
}
```

Rules for API code:

- Raise `OctopodaError` subclasses from application/domain; do not raise `HTTPException` deep in
  the stack.
- Return stable codes (`OCTO_*`). Never encode a traceback or SQL in `message`.
- `422` is reserved for request schema validation; domain validation failures should carry a
  stable domain code and appropriate status (often `400` or `409`).
- Every envelope carries `requestId` (from `RequestIdMiddleware`) and every response carries an
  `X-Request-Id` header, so a client can quote an id and we can find the request in the logs.

## Shared dependencies (`deps.py`)

| Dependency | Returns | Failure |
| --- | --- | --- |
| `get_identity_service` | `IdentityService` on a **transactional** session | — |
| `get_principal` | `Principal` (user or API token) from `Authorization: Bearer` | 401 + `WWW-Authenticate` |
| `get_org_context` | `ActorContext` resolved from `{org}` (public id or slug) + membership | 404 (never 403) |
| `require_role(minimum)` | `ActorContext` when the role is sufficient | 403 `OCTO_ID_403_ROLE_REQUIRED` |
| `get_catalog_port` | `CatalogPort` for other modules | — |
| `get_projects_service` | `ProjectsService` on the same transaction as identity | — |
| `get_project_context` | `ResolvedProject` from a flat `{project}`: row + resolved actor | 404 `OCTO_PRJ_404_NOT_FOUND` |
| `get_architecture_context` | `ResolvedArchitecture` from a flat `{architecture}` | 404 `OCTO_PRJ_404_ARCH_NOT_FOUND` |

Typed aliases keep routes short: `PrincipalDep`, `OrgContext`, `AdminContext`, `IdentityServiceDep`,
`ProjectsServiceDep`, `ProjectContext`, `ArchitectureContext`.

### Two tenancy shapes

| Route shape | How tenancy is proven |
| --- | --- |
| Nested (`/v1/orgs/{org}/...`) | `get_org_context` resolves `{org}` against the caller's memberships before the handler runs |
| Flat (`/v1/projects/{p}`, `/v1/architectures/{a}`) | load the row **without** a tenant filter, then ask identity to resolve `encode(org_, row.org_id)`; a failure is re-raised as *this resource is missing*, so the response never reveals that the row exists in another tenant |

A malformed public id on a flat route is a 404, not a 422: ids are opaque, and "not found" is the
only safe answer.

The projects and identity services share one session because both depend on `get_write_session`,
which FastAPI caches per request — one transaction, one commit, even for a route that authenticates
and writes.

Route signature example:

```python
@router.post("/orgs/{org}/tokens")
async def create_token(body: CreateTokenIn, ctx: AdminContext, service: IdentityServiceDep): ...
```

Write routes should use `get_write_session` (one transaction per request, commit on success).

## WebSocket and MCP transports

- WebSocket is a separate transport from REST. The target gateway lives in
  `app/core/realtime/` (stub); channel events are produced by the owning module. It is mounted
  as a separate route, not as an HTTP route under `/v1`.
- MCP is a separate server/transport (`app/modules/mcp/server.py` stub). It is not a REST
  resource; the HTTP path is a deployment concern. It shares the same inbound ports and tenant
  checks as REST.

## API conventions

| Concern | Convention |
| --- | --- |
| Prefix | `/v1` for product API; `/health`, `/ready` at root |
| Scope | Tenant resources under `/v1/orgs/{orgId}`; global endpoints such as `/v1/me`, `/v1/catalog`, `/v1/dsl/parse` |
| Casing | camelCase JSON ↔ snake_case Python (Pydantic aliases) |
| IDs | Prefixed ULIDs (`org_`, `prj_`, `arc_`, `cmp_`, `edg_`, `cs_`, `ver_`, `evd_`) |
| Time | ISO-8601 UTC |
| Money | Integer cents + currency |
| Pagination | Cursor: `{ data, nextCursor }` |
| Idempotency | `Idempotency-Key` on POSTs that create work/jobs |
| Concurrency | Change sets carry `baseRevision`; stale → `409` with paths |
| Long work | `202` + job/run resource; progress over WebSocket |
| Errors | Stable envelope and codes |
| Versioning | Major version in path; additive changes only within a major |

## Testing

- Unit: test error mapping and validation handlers.
- API: use `TestClient(app)` from `tests/conftest.py` (no lifespan, no infra).
- Health: `GET /health` is covered; `/ready` needs integration tests with real dependencies.
- Route contract: assert status codes, camelCase keys, error codes, auth/scope, tenant 404.
- OpenAPI: regenerate and review the diff when schemas/routes change.

## Related

- [Application shell](../README.md)
- [Module contract](../modules/README.md)
- [Shared kernel](../core/README.md)
- [Tests](../../tests/README.md)
- [API contract](../../../docs/product_context/api-data-structure.md)
