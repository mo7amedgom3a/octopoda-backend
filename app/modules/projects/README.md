# `projects` module

> **Status: scaffold.** Registered as the `projects` context; no domain logic, persistence or
> routes are implemented. This README is the design contract.

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers exist; see [Data ownership](#data-ownership). Repositories,
> services and routes are still stubs.

Owns the **tenant hierarchy below the organization**:

```
Organization (identity)
└── Project            one product, service or client engagement
    └── Architecture    one deployable system (versioned, proved)
```

It gives every other module a stable `prj_…` / `arc_…` scope and stores the metadata needed to
find an architecture: provider, region, environment and the optional repository binding.

## Why it exists

The warehouse stores one canonical graph **per architecture**, and every change set, version,
layout, evidence record and sync job belongs to an architecture inside a project inside an org.
Without a single owner of that hierarchy, modules would pass raw IDs and re-check tenancy
everywhere. `projects` is the source of truth for “does this project/architecture exist, in
which org, and what is it called?”.

Product references: [WH-1](../../../../docs/product_context/06-prd-v3.md), [API: Project/Architecture](../../../../docs/product_context/api-data-structure.md),
[08 hierarchy](../../../../docs/product_context/08-architecture-sync-contracts.md#31-hierarchy).

## Responsibilities

- Create, read, update and archive **projects** (soft delete).
- Create and list **architectures** under a project.
- Store architecture metadata: provider (`aws` in MVP), region, environment, default branch,
  optional repo root, status.
- Store a project's optional **repository binding** metadata (`provider`, `fullName`, `root`,
  `defaultBranch`). The credential/installation belongs to `git_integration`.
- Enforce unique project slug per org; stable architecture ID.
- Expose a scope-check facade: `get_architecture_scope(org_id, architecture_id)` for other
  modules to validate tenant + project + architecture membership.
- Support project creation paths: blank, template (P1), import (MVP) — by recording the source
  and emitting an event; the actual import/setup is delegated.
- Maintain `head_version_id` as a pointer to the latest version (see open question).
- Emit project/architecture events.

## Boundaries (what it does not do)

- **Does not own the architecture graph, components, connections or change sets.** That is
  `warehouse`.
- **Does not own versions, layouts, evidence or sync state.** It stores only the architecture
  metadata and a head pointer; the owning modules create/update their data.
- **Does not run imports, scans or Git operations.** It may accept “create from import” and
  delegate to `terraform`/`git_integration` via an event or port.
- **Does not store GitHub tokens or handle webhooks.** `git_integration` owns credentials and
  delivery verification; `projects` stores only non-secret repo metadata.
- **Does not own org membership/roles.** `identity` owns the tenant root; `projects` validates
  through it.
- **Does not own billing/quota.** Plan/credit checks happen elsewhere when billing lands.
- **Does not version or snapshot anything.** No graph coordinates, no evidence.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `Project` | A product/service/client engagement | ID `prj_…`; unique slug per org; archive is soft; one org owner |
| `ProjectSlug` | URL-safe human key | Lowercase, unique per org, immutable after creation (or rename emits a redirect) |
| `Architecture` | One deployable system | ID `arc_…`; belongs to exactly one project; provider/region/environment metadata; ID stable forever |
| `Environment` | `dev`, `staging`, `prod`, custom | Attribute of architecture, **not** a separate graph in MVP |
| `Provider` | `aws` in MVP | Provider-neutral data model; only `aws` enabled |
| `RepoBinding` | Optional repo mapping | `{provider: github|gitlab, fullName, root, defaultBranch}`; no secrets |
| `ArchitectureStatus` | `active`, `archived` | Soft delete; history remains readable |
| `ProjectSource` | `blank`, `template`, `import` | Records how the project was created; does not perform it |
| `ArchitectureScope` | Read DTO | `{org_id, project_id, architecture_id, provider, region, environment}` |

### Architecture lifecycle

```mermaid
stateDiagram-v2
    [*] --> active: create
    active --> active: metadata update
    active --> archived: archive (soft)
    archived --> active: restore (admin)
    archived --> [*]: retention purge
```

Rules:

- The architecture ID never changes; handles/names can.
- Archive does not delete graph, versions, evidence or audit.
- Provider/region should be immutable **after the first version**; changing them creates a new
  architecture. Enforce this rule when versions exist.
- Environment is a label on the architecture, not a separate graph (MVP). Multi-environment
  composition is later.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` composition root | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Project/architecture schemas | stub |
| `api/dependencies.py` | Scope/auth wiring | stub |
| `application/services.py` | Use cases | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | Project/architecture | implemented |
| `domain/value_objects.py` | Slug, provider, region, environment | implemented |
| `domain/exceptions.py` | Stable codes | stub |
| `domain/events.py` | Project/architecture events | stub |
| `domain/repositories.py` | Repository Protocols | stub |
| `ports/inbound.py` | Project/architecture facade | stub |
| `ports/outbound.py` | Identity, audit, delegation ports | stub |
| `infrastructure/models.py`, `mappers.py`, `repositories.py` | Persistence | models + mappers implemented; repositories stub |
| `adapters/` | Identity/audit adapters | empty |

## Public contract (target)

```python
class ProjectsFacade(Protocol):
    async def get_project(self, org_id: str, project_id: str) -> ProjectDTO: ...
    async def list_projects(self, org_id: str, cursor: str | None) -> Page[ProjectDTO]: ...
    async def create_project(self, cmd: CreateProject) -> ProjectDTO: ...
    async def get_architecture(self, org_id: str, architecture_id: str) -> ArchitectureDTO: ...
    async def get_architecture_scope(self, org_id: str, architecture_id: str) -> ArchitectureScope: ...
    async def create_architecture(self, cmd: CreateArchitecture) -> ArchitectureDTO: ...
```

Outbound ports:

- `IdentityPort` — validate org membership/role.
- `AuditPort` — record project/architecture mutations.
- `ProjectEventPort` (or outbox) — emit created/archived events for delegates (import setup,
  UI cache).

Other modules should call only `ProjectsFacade`; they must not query `projects` tables.

## Use cases and business rules

1. **Create project** — requires org membership with `engineer`+; unique slug per org; source
   `blank|template|import`; if `import`, emit an event/return a job handoff; no partial project
   on failure.
2. **Update project** — rename/description/plan metadata; slug changes are restricted (stable
   URLs); audited.
3. **Archive project** — soft delete; admin+; block if it would orphan a billing contract
   (when billing exists); graph/versions remain readable for admins.
4. **List/get projects** — org-scoped, cursor paginated; viewers can read.
5. **Create architecture** — provider `aws`, region, environment; unique name per project;
   creates the first empty graph? **No** — graph creation stays in `warehouse`; emit
   `architecture.created` so warehouse can initialize a root graph revision.
6. **Update architecture metadata** — name/environment; provider/region locked after first
   version.
7. **Archive architecture** — soft delete; disappears from active lists, remains readable for
   audit/restore.
8. **Bind repository** — store non-secret metadata; validate format (`owner/repo`, root path,
   default branch); only one binding per project in MVP; `git_integration` verifies access.
9. **Scope check** — resolve `{org, project, architecture}` and reject mismatches with 404; this
   is the single tenant gate other modules use.
10. **Head pointer** — when a version is created, update `architectures.head_version_id` through
    an explicit port/event; never trust a client-provided head.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET`, `POST` | `/v1/orgs/{orgId}/projects` | List/create projects |
| `GET`, `PATCH`, `DELETE` | `/v1/orgs/{orgId}/projects/{projectId}` | Read/rename/archive |
| `GET`, `POST` | `/v1/orgs/{orgId}/projects/{projectId}/architectures` | List/create architectures |
| `GET`, `PATCH`, `DELETE` | `/v1/orgs/{orgId}/architectures/{archId}` | Read/update/archive |
| `PUT` | `/v1/orgs/{orgId}/projects/{projectId}/repo` | Bind/update repo metadata |
| `POST` | `/v1/orgs/{orgId}/projects/{projectId}/imports` | Create project from import (delegates to terraform) |

The exact paths must align with the chosen API contract. `GET /v1/architectures/{id}` may be
more convenient for clients; decide once and keep it consistent. Contract:
[API/data structures](../../../../docs/product_context/api-data-structure.md).

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `project.created` | Project committed | audit, UI, notifications |
| `project.archived` | Soft delete | audit, module cleanup/read models |
| `architecture.created` | Architecture committed | warehouse (initialize empty graph), audit |
| `architecture.archived` | Soft delete | audit |
| `architecture.head_changed` | New head version pointer | UI/read models (if versions does not own it) |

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

- **Consumes:** `identity` (org/member role), `audit` (append-only).
- **Exposed to:** `warehouse` (scope), `versions`, `layout`, `dsl`, `terraform`, `evidence`,
  `sync`, `git_integration`, `agents`, `mcp`, `ui_schema`.
- **Delegates:** import setup to `terraform`; repository access/verification to
  `git_integration`; graph initialization to `warehouse`.
- **Never:** imports another module's internals; writes graph/version/layout/evidence tables.

```
API → projects.application → projects.domain
                          → IdentityPort (adapter) → identity.ports.inbound
                          → AuditPort (adapter)
                          → event/outbox → warehouse initializes graph
```

## Invariants and security

- Every project belongs to exactly one org; every architecture belongs to exactly one project.
- Tenant scope is validated on every read/write, including nested paths; cross-tenant → 404.
- Project/architecture IDs are stable and never reused.
- Archive is soft; no cascade deletes of graph/versions/evidence/audit.
- Repo metadata contains **no credentials**; never store GitHub tokens in this module.
- Slug uniqueness and format validation; no path traversal in repo `root`.
- Head pointer changes only through the version-creation path, never directly from a client.

## Testing focus

- Unique slug per org; duplicate rejected; case normalization.
- Cross-tenant project/architecture access → 404.
- Archive hides from active lists but preserves history; restore works.
- Architecture provider/region immutable after first version (once versions exist).
- One repo binding per project; malformed repo/root rejected; no secrets accepted.
- `get_architecture_scope` returns the correct org/project/architecture and rejects mismatches.
- Head pointer updates only from the version path (idempotent).
- Pagination and list ordering stable by `(created_at, id)`.

## Open questions / next steps

1. **Head version ownership** (D3): does `versions` own `head_version_id`, or does `projects`
   store a pointer updated by an event? Pick one writer and document it.
2. **Architecture creation:** should `create_architecture` create the initial empty graph
   synchronously via `warehouse`, or emit `architecture.created` and let warehouse initialize?
   Synchronous is simpler for the first read; event is looser coupling.
3. **Project creation from import/template:** does the API return a project immediately and a
   job, or wait for the import? Recommend immediate project + `import` job.
4. **Repo binding cardinality:** one repo per project vs per architecture. Product model shows
   repo on project; confirm with Git flow.
5. **Slug rename policy:** stable URL vs redirect. Recommend immutable after creation.
6. **Projects per org limits** (plan entitlements) — enforced here or in billing later?

## Related

- [Modules index](../README.md) · [Backend overview](../../../README.md) · [Architecture](../../../docs/architecture.md)
- [Identity](../identity/README.md) · [Warehouse](../warehouse/README.md) · [Versions](../versions/README.md)
- [Sync contracts §3.1](../../../../docs/product_context/08-architecture-sync-contracts.md#31-hierarchy)
- [API/data structures](../../../../docs/product_context/api-data-structure.md)
