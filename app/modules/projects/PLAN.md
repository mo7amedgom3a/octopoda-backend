# `projects` module — build plan (M-PRJ-01+)

**Status:** implemented **and verified** (28 Nov 2026) · **Prereq:** identity **done** (dev JWT,
actor/tenant guards)
**Tickets:** M-PRJ-01 (3 h in the backlog; realistically ≈8 h)
**Contract:** [README](README.md) · **Phase:** P1 in
[mvp-execution-plan.md](../../../../docs/backlog/mvp-execution-plan.md)

## Result

All five work packages shipped in one pass. `make lint` green (ruff, format, mypy strict, 4/4
contracts), `make test` **314 passed** (was 259: +36 unit, +19 integration), the eight routes are
live and the frontend client is regenerated. Decisions P1–P10 held; P11–P18 were added during the
build to settle what the plan left implicit (see [Decisions](#decisions)).

Three deviations from the text below, all deliberate:

1. `resolve_slug` / `clean_name` live in `application/services.py` (private helpers), not in
   `policy.py` — policy stays authorization-only.
2. A user-supplied slug must already be lowercase: the request schema rejects `Orders-Platform` with
   422 instead of silently lowercasing it. The service still lowercases as a second line of defence.
3. Building it exposed a pre-existing bug: a model-level Pydantic validator makes
   `RequestValidationError.errors()` carry the raised `ValueError` in `ctx`, which made the shared
   handler return **500** instead of 422. Fixed in `app/core/errors.py` with a regression test.

## Goal

Own the tenant hierarchy below the organization so every later module has a stable `prj_…` / `arc_…`
scope to hang a graph, version, layout, evidence and change set on.

**Success criteria**

1. Create/list projects under an org, read/rename/archive a project.
2. Create/list architectures under a project; read/rename/archive an architecture.
3. Every route is tenant-scoped: another org's project/architecture → **404** (never 403).
4. Duplicate slug → **409 `OCTO_PRJ_409_SLUG_TAKEN`** (relies on `uq_projects_org_id_slug`).
5. Archived resources disappear from lists and reject writes (`409`), but remain readable.
6. `ProjectsFacade` exposes `get_architecture_scope(org_id, architecture_id)` for `warehouse`.
7. `make lint test` green; `make openapi` + `pnpm gen:api` clean.

## Starting point (verified before the build)

| Thing | State |
| --- | --- |
| Tables | `projects.projects`, `projects.architectures`, `projects.architecture_targets` — migration `0002`, **no migration needed** |
| Unique indexes | `uq_projects_org_id_slug`, `uq_architectures_project_id_slug`, `uq_architecture_targets_…` |
| Entities / rows / mappers | implemented (`Project`, `Architecture`, `ArchitectureTarget`) |
| `Environment` (dev/staging/prod/other), `Provider` (aws), `ScopeLevel` | implemented |
| Router / schemas / services / policy / repositories / ports | implemented (28 Nov 2026) |
| Tenant primitives | **available**: `OrgContext`, `PrincipalDep`, `require_role`, `ActorContext` in [`app/api/deps.py`](../../api/deps.py) |
| Slug helper | moved to `app/shared/slug.py`; identity keeps a thin wrapper for its `org` fallback |
| Pagination | `app/shared/pagination.py` (`clamp_limit`, `encode_cursor`, `decode_cursor`) |

## Scope of this build

**In:** project CRUD (create/list/read/update/archive), architecture CRUD (create/list/read/update/archive),
slug uniqueness, tenant 404s, role gates, `ProjectsFacade` + `get_architecture_scope`, pagination.

**Out (with owner):**

| Deferred | Why / owner |
| --- | --- |
| Repo binding (`PUT …/repo`) | `git_integration` owns access + credentials; no UI yet |
| Project from template / import (`source`) | P4 (M-TF-01); API returns a project, import is a separate endpoint under `terraform` |
| `architecture_targets` (multi-cloud targets) | post-MVP; AWS is the only provider |
| `head_version_id` / head pointer | **D3: not stored here** — `versions` owns the head (`max(seq)`) |
| Restore from archive | idempotent `PATCH {archived:false}` covers it; no separate route |
| Quota / plan limits | billing is not built |
| Events (`project.created`, `architecture.created`) | outbox lands in P2/M-RT-01 |
| Audit records | M-AUD-01 |

## Decisions

| # | Decision | Why |
| --- | --- | --- |
| **P1** | **Hybrid paths**: nested for collection scopes, flat for resource access — `GET|POST /v1/orgs/{org}/projects`, `GET|POST /v1/projects/{project}/architectures`, `GET|PATCH /v1/projects/{project}`, `GET|PATCH /v1/architectures/{architecture}` | Matches M-PRJ-01 exactly; a flat resource route does not need the org in the URL because the row carries `org_id` and tenancy is re-checked |
| **P2** | Flat routes resolve tenancy as: decode id → load row (unscoped) → `identity.resolve_actor(principal, encode(ORG, row.org_id))` → 404 on failure | One tenant gate for the whole API; no duplicated membership logic, no cross-module imports in the module itself |
| **P3** | **`projects` never calls `warehouse`.** Creating an architecture does **not** create `graph_heads`; warehouse ensures the head lazily (`INSERT … ON CONFLICT DO NOTHING`) on first graph read/write | `warehouse --> projects` already exists; adding `projects --> warehouse` is a cycle the module map forbids. `graph_heads` is warehouse-owned data |
| **P4** | **No `headVersionId` in responses** | D3: `projects.architectures` deliberately has no pointer column; versions owns the head. Adding it later is backward compatible |
| **P5** | `provider` and `region` are **create-only**; `PATCH` accepts `name`, `description`, `environment`, `archived` only (unknown fields → 422) | Encodes "provider/region immutable after the first version" now, without needing versions |
| **P6** | Cursor = `"<unix_micros>:<publicId>"`, ordered by `(created_at DESC, id DESC)` | Stable pagination for rows sharing a millisecond; matches the module README's testing focus |
| **P7** | Role gates: read = any member · create/rename = **engineer** · archive/restore = **admin** | From the module README (`create project — engineer+`, `archive — admin+`); enforced with identity's shared `require_role` |
| **P8** | Defaults: `provider=aws`; `region` = request or `DEFAULT_REGION = "me-central-1"`; `environment=prod` | Org-level `settings.default_region` needs an identity port; defer, keep one documented constant |
| **P9** | `slug` optional on create (derived from name); **never** changes after creation | Stable URLs; a rename is a name change, not a slug change |
| **P10** | `slugify` moves to `app/shared/slug.py` (identity re-exports it) | Two modules need it; the shared kernel is the only legal home |
| **P11** | Capability check is **role for people, scope for tokens**: `policy.require_capability(actor, minimum=Role, scope=Scope)`. A token has no role, so the two axes never mix | Tokens would be denied by a role check; reusing identity's `require_role` is impossible (no cross-module imports) |
| **P12** | Token `project_ids` allow-list is enforced: outside it → 404, listing filters to it, a pinned token cannot create a project (403) | `identity` already stores the list; ignoring it would be a hole |
| **P13** | Archive = admin; metadata writes on an archived resource → 409; `archived` cannot be combined with other fields (422); children of an archived project cannot be written | Keeps the role split unambiguous and one action per request |
| **P14** | Only `provider=aws` is accepted (422 otherwise), while the column stays provider-neutral | Catalog/warehouse/dsl are AWS-only; persisting `gcp` would be a lie |
| **P15** | One `ProjectsService` over `get_write_session`, so it shares identity's session and transaction per request | One commit point, no second connection, and auth + write are atomic |
| **P16** | Malformed `prj_`/`arc_` id → 404; malformed cursor or limit → 422 | Ids are opaque; a cursor is a client bug |
| **P17** | The facade method is implemented but no `get_projects_facade` provider is added yet | Nothing consumes it before P2 (warehouse adds three lines then) |
| **P18** | `user_id_of(actor)` is a private helper in this module; identity's private copy is untouched | Keeps the freshly-green identity module out of the diff; promote both when warehouse/audit need it |

## Dependency picture

```
GET/POST /v1/orgs/{org}/projects            → OrgContext (identity)            → ProjectsService
GET/PATCH /v1/projects/{p}                  → ProjectContext (project + actor) → ProjectsService
GET/POST /v1/projects/{p}/architectures     → ProjectContext                   → ProjectsService
GET/PATCH /v1/architectures/{a}             → ArchitectureContext              → ProjectsService

warehouse (later) → ProjectsFacade.get_architecture_scope(org_id, architecture_id)
```

`ProjectContext` / `ArchitectureContext` live in [`app/api/deps.py`](../../api/deps.py) (the composition
root), not in the module, so the module keeps zero imports of `identity`.

## API

| Method | Path | Body / query | Success | Notes |
| --- | --- | --- | --- | --- |
| `GET` | `/v1/orgs/{org}/projects` | `?limit=&cursor=&includeArchived=` | 200 `{data, nextCursor}` | viewer+ |
| `POST` | `/v1/orgs/{org}/projects` | `{name, slug?, description?}` | 201 `ProjectOut` | engineer+, 409 on slug |
| `GET` | `/v1/projects/{project}` | — | 200 `ProjectOut` | includes archived |
| `PATCH` | `/v1/projects/{project}` | `{name?, description?, archived?}` | 200 `ProjectOut` | rename engineer+, archive admin+ |
| `GET` | `/v1/projects/{project}/architectures` | `?limit=&cursor=&includeArchived=` | 200 page | viewer+ |
| `POST` | `/v1/projects/{project}/architectures` | `{name, slug?, provider?, region?, environment?, description?}` | 201 `ArchitectureOut` | engineer+, 409 on slug |
| `GET` | `/v1/architectures/{architecture}` | — | 200 `ArchitectureOut` | includes archived |
| `PATCH` | `/v1/architectures/{architecture}` | `{name?, description?, environment?, archived?}` | 200 `ArchitectureOut` | no provider/region |

Response shapes (camelCase at the edge):

```jsonc
// ProjectOut
{ "id": "prj_…", "orgId": "org_…", "slug": "orders-platform", "name": "Orders platform",
  "description": null, "archivedAt": null, "createdAt": "…", "updatedAt": "…" }

// ArchitectureOut
{ "id": "arc_…", "projectId": "prj_…", "slug": "orders-api", "name": "orders-api",
  "provider": "aws", "region": "me-central-1", "environment": "prod",
  "description": null, "archivedAt": null, "createdAt": "…", "updatedAt": "…" }
```

Error codes: `OCTO_PRJ_404_NOT_FOUND`, `OCTO_PRJ_404_ARCH_NOT_FOUND`,
`OCTO_PRJ_409_SLUG_TAKEN`, `OCTO_PRJ_409_ARCHIVED` (write to an archived resource),
`OCTO_PRJ_403_SCOPE_REQUIRED` (token missing a scope), identity's `OCTO_ID_403_ROLE_REQUIRED`
(role too low) and `OCTO_VALIDATION_FAILED` (422: bad slug, provider, payload or cursor).

## Work packages

All five packages are delivered (see [Result](#result)); the notes below are the as-planned scope.

### W1 — Shared slug helper + domain ports (≈1.5 h)

- `app/shared/slug.py` (**new**): `slugify(name, *, max_length=64, fallback="org")`; identity imports it
  (`from app.shared.slug import slugify` keeps its tests and the service working).
- `projects/domain/repositories.py`: `ProjectRepository` (`get`, `list_for_org`, `create`, `update`),
  `ArchitectureRepository` (`get`, `list_for_project`, `create`, `update`) + `ProjectFilter`/
  `ArchitectureFilter` (archived, cursor, limit).
- `projects/application/dto.py`: `ProjectPage`, `ArchitecturePage` (data + next cursor), `ArchitectureScopeDTO`.

### W2 — Repositories + service (≈2.5 h)

- `projects/infrastructure/repositories.py`: `SqlProjectRepository`, `SqlArchitectureRepository`.
  Keyset pagination on `(created_at, id)`; archived filtered by default.
- `projects/application/services.py`: `ProjectsService`, repositories injected by the composition root:
  - `create_project(actor, name, slug, description)` — engineer+, slug derived, 409 on `IntegrityError`.
  - `list_projects(actor, cursor, limit, include_archived)`.
  - `get_project(project)` — caller already resolved tenancy.
  - `update_project(actor, project, name, description, archived)` — engineer+, archive requires admin.
  - `create_architecture(actor, project, …)` — engineer+, defaults P8, 409 per project.
  - `list_architectures(project, …)`, `get_architecture(architecture)`.
  - `update_architecture(...)` — engineer+, name/description/environment/archived.
  - `get_architecture_scope(org_id, architecture_id)` — for warehouse.
- `projects/application/policy.py`: archive-vs-rename role split, archived-write rejection
  (`OCTO_PRJ_409_ARCHIVED`).
- `projects/ports/inbound.py`: `ProjectsFacade` Protocol + re-exported DTOs.

### W3 — API surface + composition root (≈2 h)

- `projects/api/schemas.py`: `ProjectOut`, `ArchitectureOut`, page wrappers, `CreateProjectIn`,
  `UpdateProjectIn`, `CreateArchitectureIn` (`provider`, `region`, `environment` enums),
  `UpdateArchitectureIn` (no provider/region).
- `projects/api/router.py`: the eight routes, `response_model_by_alias=True`.
- `app/api/deps.py`: `get_projects_service`, `get_project_context`, `get_architecture_context`,
  `ProjectContextDep`, `ArchitectureContextDep` (P2 algorithm).

### W4 — Tests (≈2 h)

**Unit** (`tests/unit/test_projects_rules.py`): slug derivation; cursor encode/decode round-trip;
archive-vs-rename role checks with a fake `ActorContext`; archived-write error.

**Integration** (`tests/integration/test_projects_api.py`, self-cleaning like the identity suite):

| Case | Expected |
| --- | --- |
| create project → list → get | 201 / 200, slug derived, camelCase keys |
| duplicate slug in the same org | 409 `OCTO_PRJ_409_SLUG_TAKEN` |
| same slug in a **different** org | 201 (uniqueness is per org) |
| viewer creates a project | 403 `OCTO_ID_403_ROLE_REQUIRED` |
| another tenant's project / architecture | 404 (both flat and nested routes) |
| create architecture with defaults | `provider=aws`, `region=me-central-1`, `environment=prod` |
| duplicate architecture slug in the project | 409 |
| rename project (engineer) vs archive (engineer) | 200 vs 403 |
| archived project | hidden from list, 409 on write, 200 on read |
| pagination | `nextCursor` continues without overlap, stable order |
| `get_architecture_scope` | correct ids; unknown/wrong org → None |

### W5 — Docs, OpenAPI, frontend (≈1 h)

- Module README status block; backend README "API today"; `app/modules/README.md` status row.
- `make openapi` → `pnpm gen:api` → `pnpm typecheck`.

**Total ≈ 9 h.**

## Edge cases

- **Slug race** (two creates at once): catch `IntegrityError` on the savepoint, re-read, return 409.
- **Malformed public id** (`prj_` with bad body): 404, not 422 — ids are opaque.
- **Archived project's architectures**: list still works for audit; creating a new architecture under an
  archived project → 409 `OCTO_PRJ_409_ARCHIVED`.
- **Token principal creating a project**: allowed if the token has `arch:write`; `created_by` is null for
  tokens (no user id).
- **Slug starting with `prj_`/`arc_`**: rejected with 422 (reserved prefixes keep id/slug
  unambiguous). Decided during the build: invalid, not "taken".
- **Empty name after slugify** (`"!!!"`): falls back to `project` / `architecture` + short suffix, or 422 —
  choose 422 `OCTO_VALIDATION_FAILED` for a name that cannot produce a slug.
- **Archived value on create**: not accepted; resources are created active.

## Verification

```bash
TOKEN=$(curl -s -X POST localhost:8000/v1/auth/dev-token | jq -r .accessToken)
ORG=$(curl -s -X POST localhost:8000/v1/auth/dev-token | jq -r .organization.id)

curl -s -X POST localhost:8000/v1/orgs/$ORG/projects -H "Authorization: Bearer $TOKEN" \
  -d '{"name":"Orders platform"}' | jq            # 201, slug orders-platform
curl -s localhost:8000/v1/orgs/$ORG/projects -H "Authorization: Bearer $TOKEN" | jq
curl -s -X POST localhost:8000/v1/projects/$PRJ/architectures -H "Authorization: Bearer $TOKEN" \
  -d '{"name":"orders-api"}' | jq                 # 201, aws / me-central-1 / prod
curl -s localhost:8000/v1/architectures/$ARC -H "Authorization: Bearer $TOKEN" | jq
curl -s -X PATCH localhost:8000/v1/projects/$PRJ -H "Authorization: Bearer $TOKEN" \
  -d '{"archived":true}' | jq                     # 200, archivedAt set
make lint test && make openapi                    # then: pnpm gen:api && pnpm typecheck
```

## Hand-off to P2 (warehouse)

- Warehouse reads the scope through `ProjectsFacade.get_architecture_scope`; it must never query
  `projects` tables.
- `graph_heads` gets created by warehouse on first use (P3), so the first change set can assume the row
  exists after `ensure_head`.
- `headVersionId` appears only when `versions` lands; the frontend treats it as optional.
