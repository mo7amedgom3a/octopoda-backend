# Data model

> **Status (27 Nov 2026):** implemented for the MVP. Migration `0002_initial_schema` creates
> **75 tables in 13 Postgres schemas** (`0003_catalog_icons` adds `catalog.icons` and
> `catalog.icon_variants`). The column-level reference is generated from the code:
> [data-model-reference.md](data-model-reference.md). The full SQL DDL snapshot is
> [database-schema.sql](database-schema.sql) (`make schema-dump`). Future-phase tables (§10) are designed here
> and get migrations when their modules land.

Sources: [data-layer.md](../../docs/product_context/data-layer.md),
[api-data-structure.md](../../docs/product_context/api-data-structure.md),
[08 sync contracts](../../docs/product_context/08-architecture-sync-contracts.md),
[PRD v3](../../docs/product_context/06-prd-v3.md),
[ui-contract.md](../../docs/product_context/ui-contract.md).

## 1. Principles

1. **The database stores data; the backend owns the rules.** Tables have primary keys and
   indexes only. There are **no foreign keys, CHECK constraints, triggers, functions, RLS
   policies or server defaults**. Relationships, enums, defaults, tenancy, cascades and
   invariants are enforced by application services. `tests/architecture/test_db_rules.py`
   fails the build if a model breaks this rule.
2. **UNIQUE indexes are the one exception**, because some guarantees can't be made race-free in
   application code: idempotency keys, a live handle per architecture, content-hash dedupe, one
   membership per user and org. They are indexes, not constraints with logic.
3. **One Postgres schema per module.** A module owns its schema and is the only code that reads
   or writes it. There is no cross-module SQL or join; modules exchange IDs through ports
   ([module contract](../app/modules/README.md)).
4. **Relational spine, JSONB documents.** Anything that is queried, joined or filtered is a
   column. Configuration, provenance payloads, manifests, ops and schemas are JSONB documents.
   Each document is validated by a Pydantic model before it's written.
5. **Store only what differs.** A component stores `overrides` (non-default values) and
   `injected` (values derived from connections). Defaults live once, in the catalog. The
   effective config is computed and never stored.
6. **History is immutable.** Revisions, the change log, versions, evidence, findings, audit and
   outbox rows are appended, never edited. The only updates are documented status or supersede
   columns.
7. **No silent loss (I10).** Unknown import types become `generic` components. Unknown document
   keys are preserved (`Document` uses `extra="allow"`; component `extensions`). Failed payloads
   go to quarantine.

## 2. Conventions

| Topic | Rule | Code |
| --- | --- | --- |
| Primary keys | `uuid`, **UUIDv7** (time-ordered), generated in Python | `app/shared/ids.py::new_id`, `IdMixin` |
| Public IDs | `<prefix>_<26 chars Crockford base32>` (ULID shape and order), e.g. `cmp_01JB…`. Encode/decode only, no lookup | `app/core/ids.py` |
| Tenancy | Every tenant table has `org_id uuid not null`, and its first index (or PK) leads with `org_id`. Repositories always filter by it. Cross-tenant access → 404 | `TenantMixin` |
| References | `<thing>_id uuid` plus an index, **no FK**. Cross-module IDs are validated through the owning module's inbound port | — |
| Enums | `varchar(32)` holding a Python `StrEnum` value; no native type and no CHECK. New values don't need a migration | `app/core/db/types.py::str_enum` |
| Documents | `jsonb`, camelCase keys (API casing); unknown keys are kept | `app/shared/entity.py::Document` |
| Time | `timestamptz` UTC, set by the app (`default=`/`onupdate=` in Python) | `app/shared/clock.py`, `TimestampsMixin` |
| Soft delete | `deleted_at` / `archived_at`; live-only uniqueness via partial unique index | `SoftDeleteMixin`, `ArchivedMixin` |
| Money | `bigint` cents (`*_cents`) + `currency`; unit prices in `price_micros` | — |
| Index names | `uq_<table>_<cols>` / `ix_<table>_<cols>`, unique within a schema | `app/core/db/types.py::index` |

Every table has three representations, and they must stay aligned. The guard tests check this:

| Layer | File | Example |
| --- | --- | --- |
| ORM row (SQLAlchemy 2, typed) | `app/modules/<m>/infrastructure/models.py` | `ComponentRow` |
| Domain entity (Pydantic v2) | `app/modules/<m>/domain/entities.py` | `Component` |
| Enums + JSONB documents | `app/modules/<m>/domain/value_objects.py` (+ `app/shared/vocabulary.py`) | `Lifecycle`, `SourceRef` |
| Mapping | `app/modules/<m>/infrastructure/mappers.py` → `app/core/db/mapping.py` | `to_entity(Component, row)`, `to_row(component, ComponentRow)` |

The domain layer never imports SQLAlchemy (import-linter contract). Row classes import domain
enums; entities never import rows.

## 3. Schema map

| Schema | Owner | Tables | Tenant |
| --- | --- | --- | --- |
| `identity` | identity | organizations, users, memberships, invitations, api_tokens, entitlements | yes (orgs/users global) |
| `projects` | projects | projects, architectures, architecture_targets | yes |
| `catalog` | catalog | 24 tables: canonical taxonomy, providers, resource types/schemas, mappings, rules, prices, policy rules, icons + icon variants | **no** (global) |
| `warehouse` | warehouse | graph_heads, components, connections, component_revisions, connection_revisions, provenance, revisions, change_sets, proposals, conflicts | yes |
| `layout` | layout | layouts | yes |
| `versions` | versions | versions, version_evidence, share_links | yes |
| `evidence` | evidence | runs, run_steps, evidence, evidence_targets, findings, finding_waivers, cost_estimates, cost_lines | yes |
| `terraform` | terraform | import_jobs, export_jobs, file_ownership | yes |
| `sync` | sync | adapter_manifests (global), adapter_states, sync_attempts, quarantine_items | yes |
| `git` | git_integration | repositories, webhook_deliveries, ci_syncs, pull_requests, pr_comments | yes |
| `agents` | agents | sessions, messages, runs, tool_calls, knowledge_chunks (pgvector) | yes (global corpus allowed) |
| `audit` | audit | events | yes |
| `core` | shared kernel | outbox_events, idempotency_keys | yes |

`dsl`, `mcp` and `ui_schema` are stateless: they have no tables and read through other modules'
ports. LangGraph's checkpoint tables are created by the library's Postgres saver in the
`agents` schema and are excluded from Alembic autogenerate (`migrations/env.py`).

## 4. How the architecture graph is stored

The graph uses a **hybrid** model: a live head that change sets mutate, plus content-addressed
revisions that versions point at.

```mermaid
flowchart LR
    CS[change_sets<br/>typed ops + base revision] -->|pipeline validates| APPLY{apply in one tx}
    APPLY --> HEAD[graph_heads.revision + 1]
    APPLY --> LIVE[components / connections<br/>live head]
    APPLY --> PROV[provenance<br/>current writer per path]
    APPLY --> REV[component_revisions / connection_revisions<br/>content-addressed, deduped]
    APPLY --> LOG[revisions<br/>append-only change log]
    APPLY --> OUT[core.outbox_events]
    REV --> VER[versions.manifest<br/>componentId → revisionId]
```

- **Optimistic concurrency (I4):** a change set carries `base_revision`. The apply runs
  `UPDATE warehouse.graph_heads SET revision = revision + 1 WHERE architecture_id = :a AND revision = :base`.
  Zero rows updated means the base is stale: return 409, or rebase if the change set is
  `rebaseable`.
- **Idempotency (08 §4.5):** `uq_change_sets_org_id_idempotency_key`. Replaying a key returns
  the stored result.
- **Live handles:** `uq_components_architecture_id_handle WHERE deleted_at IS NULL`. Renames
  keep `id`; a soft-deleted handle can be reused.
- **Revisions:** the canonical JSON of a component is hashed (sha256) and stored once per
  architecture (`uq_component_revisions_architecture_id_content_hash`). A version's `manifest`
  maps each component and connection ID to its revision ID. With 500 components and 1,000
  versions, only the components that changed are stored again.
- **Provenance (I5):** one row per `(subject_id, path)` holds the current authority, source,
  ref and actor. Full history is in `revisions.ops` and `change_sets`.
- **Layout (I6):** lives in `layout.layouts` with its own `revision`. It never touches
  `graph_heads`, never creates a version and never changes generated code.
- **Versions (I7):** `versions.versions` rows are immutable. `status = creating → ready`
  covers the window while the S3 snapshot (`snapshot_uri`) is written (decision D4). Restoring
  creates a `restore` change set.

## 4a. Icons (catalog assets on Cloudflare R2)

Resource icons are **catalog data**, not frontend files. The official AWS Architecture Icons
package (release 2026-07-31, 1,852 SVGs) is uploaded to the public R2 bucket
`octopoda-catalog-assets` and registered as **809 icons** (`catalog.icons`) with **1,852
variants** (`catalog.icon_variants`: size 16/32/48/64, theme default/light/dark).

| Set | Count | Key pattern | Example |
| --- | --- | --- | --- |
| service | 304 | `aws/service/<category>/<service>` | `aws/service/compute/amazon-ec2` |
| resource | 466 | `aws/resource/<service>/<resource>` | `aws/resource/aws-lambda/lambda-function` |
| group | 13 | `aws/group/<name>` (containers: VPC, subnets, region, account…) | `aws/group/virtual-private-cloud-vpc` |
| category | 26 | `aws/category/<category>` | `aws/category/compute` |

- **IDs** are deterministic (`uuid5(key)`): the same icon has the same id in every environment
  and after every re-sync, so catalog rows can reference it safely.
- **Keys** are referenced from the rest of the catalog: `catalog.services.icon_key`,
  `catalog.canonical_kinds.icon_key` and `resource_schema_versions.ui_hints.icon`. The frontend
  never hardcodes an icon file.
- **Storage:** `storage_prefix` (e.g. `icons/aws/2026-07-31/service/compute/amazon-ec2/`) plus
  `object_key` per variant (`…/64.svg`, `…/64-light.svg`). Paths are versioned by package
  release, so objects are immutable (`Cache-Control: public, max-age=31536000, immutable`).
- **URLs are not stored.** The API returns `ASSETS_CDN_BASE_URL + object_key`. Today that is the
  bucket's `r2.dev` URL; switching to a custom domain (e.g. `icons.<domain>`) is a config change.
- **CORS:** GET/HEAD from any origin, which the canvas needs to inline SVGs on PNG/SVG export.
- **API:** `GET /v1/catalog/icons?set=&category=&provider=&q=&limit=&cursor=` and
  `GET /v1/catalog/icons/{key}` return id, key, name, prefix, URL and variants.
- **Operations:** `make r2-provision` (bucket, r2.dev, CORS) and `make sync-icons` (upload
  changed files, upsert rows). Both are idempotent. A new AWS icon release goes under a new
  dated prefix; old objects keep working.

## 5. Entity relationships (logical, no FKs)

### Tenancy, projects and the graph

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ MEMBERSHIPS : has
    USERS ||--o{ MEMBERSHIPS : joins
    ORGANIZATIONS ||--o{ API_TOKENS : issues
    ORGANIZATIONS ||--o| ENTITLEMENTS : "plan & limits"
    ORGANIZATIONS ||--o{ PROJECTS : owns
    PROJECTS ||--o{ ARCHITECTURES : groups
    ARCHITECTURES ||--o{ ARCHITECTURE_TARGETS : "deploys to"
    ARCHITECTURES ||--|| GRAPH_HEADS : "head revision"
    ARCHITECTURES ||--o{ COMPONENTS : contains
    COMPONENTS ||--o{ COMPONENTS : "parent_id / owned_by_id"
    COMPONENTS ||--o{ CONNECTIONS : "from / to"
    COMPONENTS ||--o{ COMPONENT_REVISIONS : "snapshots"
    CONNECTIONS ||--o{ CONNECTION_REVISIONS : "snapshots"
    COMPONENTS ||--o{ PROVENANCE : "per path"
    ARCHITECTURES ||--o{ CHANGE_SETS : "mutated by"
    CHANGE_SETS ||--o| REVISIONS : "applied as"
    CHANGE_SETS ||--o| PROPOSALS : "awaits decision"
    CHANGE_SETS ||--o{ CONFLICTS : raises
    ARCHITECTURES ||--o{ LAYOUTS : "per view / user"
    ARCHITECTURES ||--o{ VERSIONS : history
    VERSIONS }o--o{ COMPONENT_REVISIONS : "manifest"
    VERSIONS ||--o{ VERSION_EVIDENCE : freezes
    VERSIONS ||--o{ SHARE_LINKS : "read-only links"
```

### Evidence, import/export, sync and Git

```mermaid
erDiagram
    ARCHITECTURES ||--o{ RUNS : "scans / cost"
    RUNS ||--o{ RUN_STEPS : steps
    RUNS ||--o{ EVIDENCE : produces
    EVIDENCE ||--o{ EVIDENCE_TARGETS : "pinned to"
    EVIDENCE ||--o| FINDINGS : "typed as"
    EVIDENCE ||--o| COST_ESTIMATES : "typed as"
    COST_ESTIMATES ||--o{ COST_LINES : "per component"
    FINDINGS }o--o{ FINDING_WAIVERS : "by fingerprint"
    ARCHITECTURES ||--o{ IMPORT_JOBS : "plan.json"
    IMPORT_JOBS ||--o| CHANGE_SETS : proposes
    VERSIONS ||--o{ EXPORT_JOBS : renders
    ARCHITECTURES ||--o{ FILE_OWNERSHIP : "per file"
    PROJECTS ||--o{ ADAPTER_STATES : "Sync Health"
    PROJECTS ||--o{ SYNC_ATTEMPTS : attempts
    PROJECTS ||--o{ QUARANTINE_ITEMS : quarantine
    PROJECTS ||--o{ REPOSITORIES : "bound to"
    REPOSITORIES ||--o{ CI_SYNCS : "per commit"
    CI_SYNCS ||--o| IMPORT_JOBS : uploads
    REPOSITORIES ||--o{ PULL_REQUESTS : "from proposals"
    PULL_REQUESTS ||--o| VERSIONS : "merge → version"
    REPOSITORIES ||--o{ PR_COMMENTS : posts
```

### Catalog (global)

```mermaid
erDiagram
    CANONICAL_CATEGORIES ||--o{ CANONICAL_KINDS : groups
    CANONICAL_KINDS ||--o{ CANONICAL_KIND_ATTRIBUTES : has
    CANONICAL_ATTRIBUTES ||--o{ CANONICAL_KIND_ATTRIBUTES : in
    PROVIDERS ||--o{ SCOPE_LEVELS : hierarchy
    PROVIDERS ||--o{ REGIONS : regions
    PROVIDERS ||--o{ SERVICES : sells
    SERVICES ||--o{ RESOURCE_TYPES : "IaC types"
    RESOURCE_TYPES ||--o{ RESOURCE_SCHEMA_VERSIONS : versions
    RESOURCE_TYPES ||--o{ RESOURCE_ATTRIBUTES : attributes
    CANONICAL_KINDS ||--o{ KIND_MAPPINGS : "maps to"
    RESOURCE_TYPES ||--o{ KIND_MAPPINGS : "maps from"
    RESOURCE_TYPES ||--o{ CONTAINMENT_RULES : "parent / child"
    CANONICAL_KINDS ||--o{ CONNECTION_RULES : "from / to"
    CONNECTION_RULES ||--o{ CONNECTION_IMPLEMENTATIONS : "per provider"
    RESOURCE_TYPES ||--o{ COMPANION_RULES : "owner → companion"
    RESOURCE_TYPES ||--o{ PRICE_DIMENSIONS : billed
    PRICE_DIMENSIONS ||--o{ PRICES : prices
```

### Agents, audit, core

```mermaid
erDiagram
    PROJECTS ||--o{ SESSIONS : chats
    SESSIONS ||--o{ MESSAGES : transcript
    SESSIONS ||--o{ AGENT_RUNS : runs
    AGENT_RUNS ||--o{ TOOL_CALLS : calls
    AGENT_RUNS ||--o| PROPOSALS : "creates (never applies)"
    KNOWLEDGE_CHUNKS }o--|| CORPUS : "pgvector (hnsw, cosine)"
    ORGANIZATIONS ||--o{ AUDIT_EVENTS : "append-only"
    ORGANIZATIONS ||--o{ OUTBOX_EVENTS : "relay → WS"
    ORGANIZATIONS ||--o{ IDEMPOTENCY_KEYS : "POST replay"
```

## 6. What the backend enforces (because the database doesn't)

| Rule | Where |
| --- | --- |
| Referenced rows exist and belong to the same org/architecture | application services, via the owning module's inbound port |
| A component's `parent_id` satisfies the catalog's `allowedParents`; no containment cycles | `warehouse/domain/change_set/validators.py` |
| Connection endpoints are live components in the same architecture; the intent is allowed for the kind pair | warehouse pipeline + catalog port |
| Enum values are valid | Python `StrEnum` + Pydantic on every write |
| Required fields and defaults | Pydantic entities (`default_factory`), ORM Python defaults |
| Deleting a component soft-deletes its edges as a proposal; evidence becomes `orphaned_at` | warehouse + evidence services |
| Append-only tables are never updated (except documented status columns) | repositories expose no update for them |
| Tenant scoping on every query | repositories take `org_id`; tests assert cross-tenant 404 |
| `graph_heads.revision` only moves forward, by one, per applied change set | warehouse apply (`UPDATE … WHERE revision = :base`) |
| Layout never bumps the graph revision | layout module owns its own `revision` |

Guarantees that rely on **unique indexes**:

| Index | Guarantee |
| --- | --- |
| `warehouse.uq_change_sets_org_id_idempotency_key` | change-set replay is a no-op |
| `warehouse.uq_components_architecture_id_handle` (live only) | one live handle per architecture |
| `warehouse.uq_component_revisions_architecture_id_content_hash` | revision dedupe |
| `warehouse.uq_provenance_subject_id_path` | one current writer per path |
| `warehouse.uq_proposals_change_set_id` | one proposal per change set |
| `evidence.uq_evidence_org_id_idempotency_key` | evidence ingestion is idempotent |
| `terraform.uq_import_jobs_org_id_idempotency_key` | duplicate CI uploads are no-ops |
| `git.uq_webhook_deliveries_provider_delivery_id` | duplicate webhooks are no-ops |
| `versions.uq_versions_architecture_id_seq` | gapless, race-free version numbers |
| `layout.uq_layouts_architecture_id_view_id_user_id` (nulls not distinct) | one shared + one per-user layout per view |
| `core.uq_idempotency_keys_org_id_scope_key` | HTTP `Idempotency-Key` replay |
| `identity.uq_memberships_org_id_user_id`, `uq_users_email`, `uq_api_tokens_token_prefix` | identity uniqueness |

## 7. JSONB documents

| Column | Pydantic model | Notes |
| --- | --- | --- |
| `warehouse.components.overrides` / `injected` | `dict` (shape per kind) | validated against `catalog.resource_schema_versions.json_schema` |
| `warehouse.components.source_refs` | `list[SourceRef]` | Terraform address, file, line, `managedBy` |
| `warehouse.components.ownership` | `Ownership` | team, owner, costCenter |
| `warehouse.change_sets.ops`, `warehouse.revisions.ops` | `list[ChangeOp]` | discriminated by `op` (`component.add` … `proposal.resolve`), `domain/change_set/ops.py` |
| `warehouse.change_sets.validation` | `ValidationResult` | issues with stable `OCTO_*` codes and suggested fixes |
| `*.actor`, `*.created_by`, `*.requested_by` | `ActorRef` | user / agent (+client) / ci / system |
| `warehouse.conflicts.ours` / `theirs` | `ConflictSide` | value + authority + source + ref + timestamp |
| `warehouse.proposals.diff` / `impact` | `ProposalDiff` / `ProposalImpact` | added/changed/removed/renamed; blast radius, cost/findings delta |
| `versions.versions.manifest` | `VersionManifest` | `{components: {id: revisionId}, connections: {…}}` |
| `layout.layouts.nodes` / `edges` / `viewport` | `NodeLayout` / `EdgeLayout` / `Viewport` | ui-contract fields: position, size, color, four edge points, spacing, collapsed, pinned |
| `catalog.resource_schema_versions.ui_hints` | `UiHints` | container/node/hybrid shape, icon, groups, widgets (drives backend-driven UI) |
| `sync.adapter_manifests.manifest` | `AdapterManifest` | 08 §5.1 |
| `evidence.findings.fix` | `FindingFix` | ops that become a proposal |

## 8. API types → tables

| API type (api-data-structure.md) | Table(s) |
| --- | --- |
| `Org`, `Member`, `ApiToken` | `identity.organizations`, `identity.memberships`, `identity.api_tokens` |
| `Project`, `Architecture` | `projects.projects`, `projects.architectures` (+ `warehouse.graph_heads` for the head revision; latest version from `versions.versions`) |
| `OAG` (nodes/edges maps) | `warehouse.components` + `warehouse.connections` (head) or `versions.manifest` → revisions |
| `Layout` | `layout.layouts` |
| `ChangeSet`, `ChangeOp` | `warehouse.change_sets` (`ops` JSONB) |
| `Version` | `versions.versions` + `version_evidence` |
| `Proposal` | `warehouse.proposals` + its `change_sets` row |
| `ModelRun`, `Finding`, `CostEstimate` | `evidence.runs` / `run_steps`, `evidence.findings`, `evidence.cost_estimates` / `cost_lines` |
| `CatalogKind` | `catalog.resource_types` + `resource_schema_versions` + `containment_rules` + `connection_rules` (projection) |
| `DomainEvent` | `core.outbox_events` |
| CI sync request / report | `git.ci_syncs` + `terraform.import_jobs` |
| Idempotency keys, WS replay | `core.idempotency_keys`; WS replay is served from Redis (not stored) |

The API doc placed run live state, leases, the credit ledger and WebSocket subscriptions in
DynamoDB. Per data-layer.md, **all relational and run state lives in Postgres**. WebSocket
connections and presence are ephemeral and live in Redis.

## 9. Decisions recorded here

| # | Decision |
| --- | --- |
| D1 | A component stores both `canonical_kind_id` (cloud-neutral, e.g. `serverless_function`) and `resource_type_key` (Terraform-aligned, e.g. `aws_lambda_function`). The API's `kind` is `resource_type_key` for the MVP; `generic` covers unknown imports |
| D2 | One internal intent enum (`app/shared/vocabulary.py::Intent`, 11 values). The public API's 7 coarse intents map onto it (documented on the enum) |
| D3 | `projects.architectures` has no `head_version_id`. The graph head lives in `warehouse.graph_heads`; the latest version is `max(seq)` in `versions.versions`. There are no dual writes |
| D4 | `versions.status` (`creating`, `ready`, `failed`) makes the S3 snapshot step visible; orphans are garbage-collected |
| D5 | Catalog tables exist now; a seed loader fills them from `catalog/definitions/*.yaml`. `CatalogPort` hides the source |
| — | IDs: UUIDv7 in the DB, prefixed base32 at the edge (data-layer.md), so no lookup table is needed |

## 10. Designed for later phases (not migrated yet)

Each block becomes a schema owned by a new module when its phase starts. The conventions above
apply unchanged.

**`proofs`** (Phase 3, live proof lab):
- `proofs`: id, org_id, version_id, graph_hash, number (unique per org), profile, provider, region, status, target jsonb, preflight jsonb, approved_by, approved_at, pool_account_id, execution_ref, result jsonb, stop_reason, created_at, finished_at.
- `proof_steps`: (proof_id, name) PK, org_id, status, started_at, finished_at, detail jsonb.
- `proof_meter`: (proof_id, sampled_at) PK, org_id, spent_micros, resources. Monthly partitions.
- `chaos_runs`: id, org_id, proof_id, experiment, provider_action, status, timeline jsonb, verdict, proposal_id, created_at.

**`platform`** (Octopoda-owned accounts, no tenant data):
- `pool_accounts`: id, provider, external_ref (unique), region, profile, state, quotas jsonb, updated_at.
- `leases`: id, pool_account_id, proof_id, org_id, leased_at, returned_at, cleanup jsonb. **Unique index `(pool_account_id) WHERE returned_at IS NULL`** = one active lease per account.

**`billing`** (BI-2 metering, BI-3 Stripe/local gateways):
- `credit_ledger`: id, org_id, kind (purchase|grant|hold|release|charge|adjustment), amount_cents, proof_id, external_ref, created_at. Append-only; balance = sum.
- `credit_balances`: org_id PK, balance_cents, held_cents, updated_at. Maintained in the same transaction as the ledger insert, by the service.
- `subscriptions`: org_id PK, plan, seats, gateway, gateway_ref, renews_at.
- `usage_events`: id, org_id, meter (import|scan|export|agent_call), quantity, subject_id, occurred_at. Append-only, reconcilable.

**`collab`** (CO-1 comments, Phase 2):
- `comment_threads`: id, org_id, architecture_id, subject_type, subject_id, version_id, resolved_at, resolved_by, created_at.
- `comments`: id, org_id, thread_id, author jsonb, body, edited_at, created_at.

**`advisor`** (design comparison):
- `comparisons`: id, org_id, architecture_id, budget jsonb, slo jsonb, status, recommended_candidate_id, created_at.
- `comparison_candidates`: id, org_id, comparison_id, dsl text, estimate_id, proof_id, score jsonb.

**`catalog`** additions (AU-3 templates):
- `templates`: id, org_id (null = public), slug, name, description, created_at.
- `template_versions`: id, template_id, version, octo text, inputs jsonb, outputs jsonb, created_at. Unique `(template_id, version)`.

## 11. Retention and growth

| Data | Policy |
| --- | --- |
| `core.outbox_events` | delete published rows after 7 days |
| `core.idempotency_keys` | delete after `expires_at` (24 h; 7 days for adapter keys) |
| `audit.events` | 12 months by default (configurable), then export to S3 (Parquet) |
| `evidence.run_steps` | 12 months |
| `warehouse.conflicts` | unresolved after 14 days → `superseded` (service job) |
| `versions.share_links` | expired links return 410; rows kept for audit |

Retention runs as Temporal schedules in the backend, never as database jobs. When
`audit.events`, `core.outbox_events` or `evidence.run_steps` outgrow one table, convert them to
monthly range partitions. The PK becomes `(id, occurred_at)`, and partitions are created by a
backend schedule. If tenant volume demands it, `warehouse.*` and `versions.*` can be
hash-partitioned by `org_id` with the same keys.

## 12. Changing the schema

1. Edit the module's `domain/value_objects.py` / `domain/entities.py`, then
   `infrastructure/models.py`, and register the row in `infrastructure/mappers.py::ROW_FOR`.
2. `uv run alembic revision --autogenerate -m "…"` (enum columns are rendered as
   `sa.String(length=32)` automatically). Add `CREATE SCHEMA` for any new schema. With the
   stack running, `migrate-watch` applies the new revision as soon as the file is saved.
3. `uv run alembic upgrade head && uv run alembic check` (must report no pending operations).
4. `uv run pytest` runs the DB rule guard tests plus the integration tests against a migrated DB.
5. `uv run python -m scripts.schema_reference > docs/data-model-reference.md` and `make schema-dump`.
