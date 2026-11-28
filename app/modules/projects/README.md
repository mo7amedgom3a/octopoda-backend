# `projects` module

> **Status: implemented (28 Nov 2026).** Projects and architectures are live: create, list, read,
> rename, archive and restore, with tenant-scoped 404s, per-scope slug uniqueness and cursor
> pagination. `ProjectsFacade.get_architecture_scope` is the single tenant gate other modules use.
> Deferred by design: repository binding, project-from-template/import, multi-provider
> [`architecture_targets`](#responsibilities) and the version head pointer.
>
> **Build record:** [PLAN.md](PLAN.md) — decisions, API and work packages for M-PRJ-01.

Owns the **tenant hierarchy below the organization**:

```
Organization (identity)
└── Project            one product, service or client engagement
    └── Architecture    one deployable system (versioned, proved)
```

It gives every other module a stable `prj_…` / `arc_…` scope and stores the metadata needed to
find an architecture: provider, region and environment (the optional repository binding lands with
`git_integration`).

## Why it exists

The warehouse stores one canonical graph **per architecture**, and every change set, version,
layout, evidence record and sync job belongs to an architecture inside a project inside an org.
Without a single owner of that hierarchy, modules would pass raw IDs and re-check tenancy
everywhere. `projects` is the source of truth for “does this project/architecture exist, in
which org, and what is it called?”.

Product references: [WH-1](../../../../docs/product_context/06-prd-v3.md), [API: Project/Architecture](../../../../docs/product_context/api-data-structure.md),
[08 hierarchy](../../../../docs/product_context/08-architecture-sync-contracts.md#31-hierarchy).

## Responsibilities

Implemented:

- Create, read, update and archive **projects** (soft delete).
- Create and list **architectures** under a project.
- Store architecture metadata: provider (`aws` in MVP), region, environment.
- Enforce a unique project slug per org and a unique architecture slug per project.
- Expose a scope-check facade: `get_architecture_scope(org_id, architecture_id)` for other
  modules to validate tenant + project + architecture membership.

Deferred (and where it goes):

- **Repository binding** (`provider`, `fullName`, `root`, `defaultBranch`) — needs columns that do
  not exist yet, so it ships with `git_integration`, which also owns the credentials.
- **Create from template/import** — `terraform` owns the import; the project is created normally
  and the job references it.
- **`head_version_id`** — deliberately absent (D3): `versions` owns the head as `max(seq)`.
- **`architecture_targets`** — multi-cloud targets are post-MVP.
- **Events / audit** — the outbox arrives with P2 (`M-RT-01`), audit with `M-AUD-01`.

## Boundaries (what it does not do)

- **Does not own the architecture graph, components, connections or change sets.** That is
  `warehouse`.
- **Does not own versions, layouts, evidence or sync state.** It stores only the architecture
  metadata; the owning modules create/update their data, including the version head.
- **Does not run imports, scans or Git operations.** It may accept “create from import” and
  delegate to `terraform`/`git_integration` via an event or port.
- **Does not store GitHub tokens or handle webhooks.** `git_integration` owns credentials and
  delivery verification; `projects` stores only non-secret repo metadata.
- **Does not own org membership/roles.** `identity` owns the tenant root; `projects` validates
  through it.
- **Does not own billing/quota.** Plan/credit checks happen elsewhere when billing lands.
- **Does not version or snapshot anything.** No graph coordinates, no evidence.

## Domain model

| Type | Meaning | Rule as implemented |
| --- | --- | --- |
| `Project` | A product/service/client engagement | ID `prj_…`; unique `slug` per org; archive is soft; `created_by` is the user or `null` for a token |
| `Architecture` | One deployable system | ID `arc_…`; belongs to exactly one project; provider/region/environment metadata; ID stable forever |
| `Environment` | `dev`, `staging`, `prod`, `other` | An attribute of the architecture, **not** a separate graph in the MVP |
| `Provider` | `aws` in the MVP | The column is provider-neutral; this module only accepts `aws` (P14) |
| `ArchitectureScopeDTO` | Read DTO for other modules | `{org_id, project_id, architecture_id, provider, region, environment, archived}` |

Not modelled (see [Responsibilities](#responsibilities)): `RepoBinding`, `ProjectSource`,
`ArchitectureStatus` (archive is `archived_at`), and `head_version_id`.

### Architecture lifecycle

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> active: metadata update (name, description, environment)
    active --> archived: archive (admin, soft)
    archived --> active: restore (admin)
    archived --> [*]: retention purge (not implemented)
```

Rules:

- The architecture ID never changes; names can, slugs cannot (P9).
- Archive does not delete graph, versions, evidence or audit.
- Provider/region are create-only from day one (P5); changing them will mean a new architecture.
- Environment is a label on the architecture, not a separate graph (MVP). Multi-environment
  composition is later.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` composition root | wired |
| `api/router.py` | Eight routes: project and architecture reads/writes | implemented |
| `api/schemas.py` | Request/response models (`extra="forbid"` on inputs) | implemented |
| `api/dependencies.py` | Module-local wiring | unused — providers live in `app/api/deps.py` |
| `application/services.py` | Use cases, slug and cursor rules | implemented |
| `application/policy.py` | Role/scope matrix, token allow-list, archived-write rule | implemented |
| `application/dto.py` | `ProjectPage`, `ArchitecturePage`, `ArchitectureWithProject` | implemented |
| `application/commands.py`, `queries.py` | Intents/reads | unused — one service, one method per use case |
| `domain/entities.py` | Project/architecture | implemented |
| `domain/value_objects.py` | Environment, scope level | implemented |
| `domain/exceptions.py` | Stable codes | unused — codes live in `application/policy.py` |
| `domain/events.py` | Project/architecture events | stub — outbox lands with P2/M-RT-01 |
| `domain/repositories.py` | Repository Protocols + filters | implemented |
| `ports/inbound.py` | `ProjectsFacade` + `ArchitectureScopeDTO` | implemented |
| `ports/outbound.py` | Identity, audit, delegation ports | unused — see [PLAN decisions](PLAN.md#decisions) |
| `infrastructure/models.py`, `mappers.py`, `repositories.py` | Persistence | implemented |
| `adapters/` | Identity/audit adapters | empty — nothing to adapt yet |

## Public contract

Other modules use one method and never touch this module's tables:

```python
# app/modules/projects/ports/inbound.py
@dataclass(frozen=True, slots=True)
class ArchitectureScopeDTO:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    provider: Provider
    region: str
    environment: Environment
    archived: bool  # lets the caller refuse graph writes without a second call


class ProjectsFacade(Protocol):
    async def get_architecture_scope(
        self, org_id: UUID, architecture_id: UUID
    ) -> ArchitectureScopeDTO | None: ...
```

`None` means "no such architecture **in this org**" — the same answer for a missing row and a row
owned by someone else, so the call cannot be used to probe other tenants. The HTTP surface is
deliberately separate: an API route resolves an `ActorContext` first, the facade does not.

Wiring lives in the composition root, [`app/api/deps.py`](../../api/deps.py), so the module keeps
zero imports of `identity`. `warehouse` will add a three-line `get_projects_facade` provider in P2;
nothing consumes the facade yet.

Outbound ports are not needed in the MVP slice: tenancy is resolved by the caller, audit lands with
`audit`, and events with the outbox (P2). Adding them before a consumer exists would be dead code.

## Use cases and business rules

| # | Use case | Rule |
| --- | --- | --- |
| 1 | **Create project** | engineer / `arch:write`; slug derived from the name or supplied (lowercase, no trailing dash, reserved `prj_`/`arc_` prefixes rejected); unique per org → 409; `created_by` is the user, `null` for a token; a token pinned to projects cannot create one |
| 2 | **Update project** | rename / re-describe: engineer; `archived` is a separate admin-only action, so one request never mixes a metadata edit with an archive; a metadata write on an archived project → 409 |
| 3 | **Archive / restore project** | admin / `admin`; soft delete via `archived_at`; idempotent; graph, versions, evidence and audit are untouched because they live elsewhere |
| 4 | **List / read projects** | viewer / `arch:read`; keyset pagination on `(created_at, id)`; archived rows hidden unless `includeArchived=true`; reading one archived project still works |
| 5 | **Create architecture** | engineer; defaults `aws` / `me-central-1` / `prod`, `provider=gcp` rejected with 422; unique slug per project; **no graph is created** (P3 — warehouse resolves its head lazily) |
| 6 | **Update architecture** | name / description / environment: engineer; provider and region are create-only, so the request schema forbids them (422) |
| 7 | **Archive / restore architecture** | admin; same read/restore rules as projects; a child of an archived project cannot be written |
| 8 | **Scope check** | `get_architecture_scope(org_id, architecture_id)` — the single tenant gate other modules use |

Deferred: repository binding (`git_integration`), create-from-template/import (`terraform`), the
version head pointer (`versions`, D3) and `architecture_targets` (post-MVP).

## API

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/v1/orgs/{org}/projects` | viewer / `arch:read` | List projects (`limit`, `cursor`, `includeArchived`) |
| `POST` | `/v1/orgs/{org}/projects` | engineer / `arch:write` | Create a project (201) |
| `GET` | `/v1/projects/{project}` | viewer / `arch:read` | Read one project, archived or not |
| `PATCH` | `/v1/projects/{project}` | metadata: engineer · archive: admin | Rename, re-describe, archive or restore |
| `GET` | `/v1/projects/{project}/architectures` | viewer / `arch:read` | List architectures of a project |
| `POST` | `/v1/projects/{project}/architectures` | engineer / `arch:write` | Create an architecture (201) |
| `GET` | `/v1/architectures/{architecture}` | viewer / `arch:read` | Read one architecture |
| `PATCH` | `/v1/architectures/{architecture}` | metadata: engineer · archive: admin | Rename, re-label, archive or restore |

Paths are **hybrid** (P1): collections are nested under their scope, a single resource is addressed
flat because the row carries its tenant and the composition root re-checks it. `{org}` accepts the
public id or the slug.

Response shape (camelCase at the edge; lists are `{data, nextCursor}`):

```jsonc
// ProjectOut
{ "id": "prj_…", "orgId": "org_…", "slug": "orders-platform", "name": "Orders platform",
  "description": null, "archivedAt": null, "createdAt": "…", "updatedAt": "…" }

// ArchitectureOut
{ "id": "arc_…", "projectId": "prj_…", "slug": "orders-api", "name": "orders-api",
  "provider": "aws", "region": "me-central-1", "environment": "prod",
  "description": null, "archivedAt": null, "createdAt": "…", "updatedAt": "…" }
```

Errors: `OCTO_PRJ_404_NOT_FOUND`, `OCTO_PRJ_404_ARCH_NOT_FOUND` (cross-tenant and malformed ids),
`OCTO_PRJ_409_SLUG_TAKEN`, `OCTO_PRJ_409_ARCHIVED`, `OCTO_PRJ_403_SCOPE_REQUIRED` (token missing a
scope), `OCTO_ID_403_ROLE_REQUIRED` (role too low, same code identity uses), 422 for validation.

There is **no `DELETE`** and no separate restore route: `PATCH {"archived": true|false}` is
idempotent in both directions, which keeps the URL stable for clients that cache it.

## Events and workflows

| Event | When | Consumers | Status |
| --- | --- | --- | --- |
| `project.created` | Project committed | audit, UI | planned with the outbox (P2) |
| `project.archived` | Soft delete | audit, read models | planned |
| `architecture.created` | Architecture committed | warehouse resolves the head lazily, so nothing depends on it | planned |
| `architecture.archived` | Soft delete | audit | planned |

No Temporal workflows are expected in this module; long-running import/export work belongs to
`terraform` and Git work to `git_integration`.

## Data ownership

Implemented in Postgres schema **`projects`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#projects).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `projects.architecture_targets` | `ArchitectureTarget` | `ArchitectureTargetRow` (PK `id`) | `(architecture_id, provider, scope_alias)` |
| `projects.architectures` | `Architecture` | `ArchitectureRow` (PK `id`) | `(project_id, slug)` |
| `projects.projects` | `Project` | `ProjectRow` (PK `id`) | `(org_id, slug)` |

## Dependencies and collaboration

- **Consumes:** `identity` (org/member role) — resolved in [`app/api/deps.py`](../../api/deps.py),
  never imported by this module.
- **Exposed to:** `warehouse` (scope), `layout`, `versions`, `dsl`, `terraform`, `evidence`,
  `sync`, `git_integration`, `agents`, `mcp`, `ui_schema`.
- **Delegates:** nothing yet. Import belongs to `terraform`, repository access to
  `git_integration`, and the graph head to `warehouse`, which reads its own table.
- **Never:** imports another module's internals; writes graph/version/layout/evidence tables.

```
HTTP route (app/api/deps.py resolves ActorContext) → projects.application → projects.domain
                                                   → projects.infrastructure (Postgres)
other modules → ProjectsFacade.get_architecture_scope
```

## Invariants and security

- Every project belongs to exactly one org; every architecture belongs to exactly one project.
- Tenant scope is validated on every read and write, including nested paths; cross-tenant → 404.
- A token pinned to specific projects sees and writes only those (404 elsewhere) and cannot create a
  project.
- Project/architecture ids are stable and never reused; slugs never change after creation.
- Archive is soft; no cascade deletes of graph/versions/evidence/audit, and archived rows stay
  readable.
- The database stores data only: the uniqueness that concurrency depends on is a unique index, every
  other rule lives in `application/policy.py` and `application/services.py`.

## Testing

- `tests/unit/test_projects_rules.py` — slug derivation and validation, cursor round-trip and
  bounds, the role/scope matrix, token allow-lists, archive rules, request-schema validators.
- `tests/integration/test_projects_api.py` — the eight routes against Postgres: create/list/get,
  duplicate slugs per scope, viewer/engineer/admin gates, cross-tenant 404s on every path shape,
  architecture defaults, archive and restore, keyset pagination, `get_architecture_scope`.
- `tests/unit/test_errors.py` — a model-level validation failure still produces a serializable
  `OCTO_VALIDATION_FAILED` envelope (regression for a 500 that the first such validator exposed).

## Decisions and open questions

Resolved (rationale in [PLAN.md](PLAN.md#decisions)):

1. **Head version ownership** — `versions` owns it as `max(seq)`; there is no `head_version_id`
   column (D3).
2. **Architecture creation** — no graph and no head row; warehouse ensures its own head lazily on
   first use (P3), so this module never calls `warehouse`.
3. **Slug rename policy** — immutable after creation (P9): a rename changes `name`, not `slug`.
4. **Provider/region** — create-only (P5); changing them will mean a new architecture, not a patch.

Still open:

5. **Project creation from import/template** — return the project immediately plus a job (the
   recommendation), or wait for the import? Belongs to P4 with `terraform`.
6. **Repo binding cardinality** — one repo per project vs per architecture. No columns exist yet, so
   the decision can wait for `git_integration`.
7. **Projects per org limits** — enforce here (this module owns the counts) or in billing later?

## Related

- [Modules index](../README.md) · [Backend overview](../../../README.md) · [Architecture](../../../docs/architecture.md)
- [Identity](../identity/README.md) · [Warehouse](../warehouse/README.md) · [Versions](../versions/README.md)
- [Sync contracts §3.1](../../../../docs/product_context/08-architecture-sync-contracts.md#31-hierarchy)
- [API/data structures](../../../../docs/product_context/api-data-structure.md)
