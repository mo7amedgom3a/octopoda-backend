# `sync` module

> **Status: MVP implemented (M-SYNC-01, 1 Dec 2026).** Registry, attempts, Sync Health and the
> `SyncPort` are live; signed adapter-event ingestion, quarantine/replay and conflict summaries are
> the next slice (they arrive with `git_integration`). Sections below marked *(target)* are still
> design.

### What is live

| Piece | Where |
| --- | --- |
| Manifests (allowlist): `dsl`, `terraform-import`, `terraform-export`, `scanners`, `cost`, `mcp`, `agents`, `github` (**disabled** until git integration) | `manifests/*.yaml`, strict loader `application/manifests.py` |
| Reporter contract (shared kernel) | `app/shared/sync.py`: `SyncReporter` (`start`, `finish`, `finish_by_key`, `record`), `SyncComponent`, `SyncStart`, `SyncFinish` |
| Health rules (pure) | `domain/health.py`: `idle / healthy / degraded / stale / error`, computed on read |
| Service + port | `application/services.py` (`SyncService` implements `SyncReporter` + `SyncPort`), `ports/inbound.py` |
| API | `GET /v1/projects/{p}/sync-health`, `GET /v1/projects/{p}/sync-attempts?component=`, `GET /v1/adapters` |
| Event | `sync.status` (outbox) when an adapter's stored status changes or an attempt fails |
| Wiring | `app/api/deps.py`: `get_sync_port`, `build_sync_port(session)` |

**Who reports:** warehouse (DSL saves → `dsl`; MCP/agent proposals → `mcp`/`agents`),
terraform import runner (`terraform-import`, coverage + "imported as generic" warnings), export
service/runner (`terraform-export`), evidence run/scan pipeline (`scanners` with skipped-tool
warnings, `cost`). Job runners open the attempt where the project is known and close it with
`finish_by_key` (`import-{job}`, `export-{job}`, `scanners-{run}`, `cost-{run}`).

**Rules as built:** a manifest with `expectedIntervalSeconds: null` is on-demand and never goes
`stale` by time; `idle` = never succeeded; a success with warnings is `degraded`; the project status
is the worst non-idle adapter. An unknown or disabled component is rejected
(`OCTO_SYNC_422_UNKNOWN_ADAPTER`). Reading health is a project read (viewer / `arch:read`).

Owns the **integration control plane**: adapter manifests, registration, Sync Health,
attempt/lag/coverage tracking, quarantine and conflict visibility. It makes “is this
architecture current?” answerable at a glance.

## Why it exists

A warehouse with many adapters (DSL, Terraform, GitHub, scanners, cost, agents) needs one
honest answer to:

- Which integrations are connected and enabled?
- When did each last succeed, and how far behind is it?
- What percentage of resources did an import actually cover?
- What failed, is it quarantined, and can it be replayed?
- Which components are in conflict or stale?

Without a first-class Sync Health surface, integrations fail silently and the warehouse loses
trust. Product references: [WH-6](../../../../docs/product_context/06-prd-v3.md),
[08 §5–§7](../../../../docs/product_context/08-architecture-sync-contracts.md#5-adapter-contract),
[05 vision §5.2](../../../../docs/product_context/05-product-vision.md).

## Responsibilities

- Store and validate **adapter manifests**:
  component, direction, contract/schema version, triggers, capabilities, write mode, authority,
  writable fields, conflict policy, idempotency, health check, evidence types, failure behavior.
- Maintain the **adapter registry** per org/project: enabled/disabled, config (non-secret),
  last manifest version.
- Record **sync attempts** with trigger, start/end, result, error class, lag, coverage.
- Compute **Sync Health** per adapter/project:
  - `healthy`: last attempt succeeded within the expected interval.
  - `degraded`: succeeded with warnings or lag > 2× interval.
  - `stale`: no success within 3× interval.
  - `error`: last attempt failed; retry scheduled.
- Track **lag** (seconds since last success), **coverage** (supported/generic counts), cursor
  and last error.
- Track **quarantine**: payloads that failed validation/signature/schema; retain, expose,
  replay after fix; dead-letter after max retries.
- Expose **conflict summaries** for components/architecture (the authoritative conflict lives in
  `warehouse`; sync aggregates for visibility).
- Provide the signed adapter-event ingestion endpoint (HMAC, timestamp, idempotency, size limit)
  and route accepted events to the owning workflow (via port/event).
- Emit `sync.status` and job progress events.
- Support manual “sync now” / replay for an adapter when the owner exposes it.

## Boundaries (what it does not do)

- **Is not the orchestrator.** Workflows live in the owning modules (`terraform`,
  `git_integration`, `evidence`). `sync` records health; it does not run imports/scans.
- **Does not parse Terraform, scanner output or GitHub payloads.** Those modules own their
  formats.
- **Does not write the graph.** It routes proposals/changes to `warehouse`; never writes
  components.
- **Does not resolve conflicts.** `warehouse` owns conflict detection/resolution; `sync` shows
  summaries and links.
- **Does not store cloud credentials, tokens or webhook secrets in plaintext.** Secrets live in
  the platform secret store; manifests/config store references.
- **Does not own billing/quota.**
- **Does not become a generic message bus**; use the outbox/Temporal for work.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `AdapterManifest` | Declarative integration contract | Versioned; validated; immutable per version |
| `AdapterRegistration` | Adapter enabled in an org/project | Config is non-secret; disabled ≠ deleted |
| `Direction` | `inbound`, `outbound`, `bidirectional` | Determines allowed write modes |
| `WriteMode` | `direct`, `propose`, `append`, `render` | Enforced by the owning module |
| `Authority` | `user`, `terraform`, `cloud`, `derived`, `evidence` | Conflict policy input |
| `ConflictPolicy` | `propose_only`, `auto_apply_if_clean`, `append_only`, `lww` | Layout uses LWW only |
| `SyncState` | Current adapter/project state | Last attempt/success, lag, cursor, coverage |
| `SyncAttempt` | Immutable attempt record | Trigger, timing, result, error class |
| `SyncHealth` | Computed status DTO | `healthy|degraded|stale|error`; reasons |
| `Coverage` | `{supported, generic, total, ratio}` | Import coverage |
| `QuarantineRecord` | Rejected payload | Hash, reason, payload ref, retry count, replay state |
| `ConflictSummary` | Visibility DTO | Links to warehouse conflict/change set |
| `Heartbeat` | Adapter liveness | Expected interval; last seen |
| `FailureBehavior` | `retry_then_quarantine`, `retry_then_skip`, `quarantine`, `reject` | From the manifest |

### Health rules

```
healthy   last_success within interval and last_attempt result ok
degraded  succeeded with warnings OR lag > 2 × interval
stale     no successful sync within 3 × interval
error     last attempt failed OR no heartbeat beyond 3 × interval (adapter-specific)
```

- Use server time; adapter timestamps are hints.
- `lagSeconds = now - last_success_at` (null if never succeeded).
- A single failed attempt does not immediately mark a healthy adapter `error` if a retry is
  scheduled within the interval; surface `error` once retries are exhausted or the failure is
  terminal.
- Health updates must be visible within 60 s of the condition.

## Manifest format (target)

See [`manifests/README.md`](manifests/README.md) for the full field list. Example:

```yaml
component: terraform-import
displayName: Terraform import
direction: inbound
contractVersion: 1.0.0
schemaVersion: 1.0.0
triggers: [manual.upload, ci.plan.upload]
capabilities: [import.plan_json, propose.components, propose.edges]
writeMode: propose
authority: terraform
writableFields: [/config/overrides/**, /sourceRefs/**]
conflictPolicy: propose_only
idempotency: header:X-Octopoda-Idempotency-Key
healthCheck: /v1/adapters/terraform-import/health
evidenceTypes: [plan_summary]
failureBehavior: retry_then_quarantine
```

Rules:

- A component not in the [component matrix](../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix)
  cannot be enabled.
- A manifest without contract tests cannot be registered in production.
- Writable fields are JSON Pointer patterns; they gate writes independent of authority.
- Manifests are versioned; a breaking change increments the major.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Health/manifest/attempt schemas | stub |
| `application/services.py` | Register, record attempt, compute health, replay | stub |
| `application/health.py` | Health computation | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | Manifest, sync state, quarantine | implemented |
| `domain/value_objects.py` | Status, lag, coverage, direction | implemented |
| `domain/repositories.py` | Manifest/state/attempt repositories | stub |
| `ports/inbound.py` | Sync facade | stub |
| `ports/outbound.py` | Adapter dispatch, warehouse conflicts, audit | stub |
| `infrastructure/` | Persistence | stub |
| `workflows/` | Reconciliation/retry workflows | stub |
| `manifests/` | Adapter manifests | `.gitkeep` only |

## Public contract (target)

```python
class SyncFacade(Protocol):
    async def register(self, registration: AdapterRegistration) -> SyncHealthDTO: ...
    async def record_attempt(self, attempt: SyncAttemptInput) -> SyncHealthDTO: ...
    async def health(self, project_id: str) -> Sequence[SyncHealthDTO]: ...
    async def adapter_health(self, component: str, project_id: str) -> SyncHealthDTO: ...
    async def quarantine(self, project_id: str, cursor: str | None) -> Page[QuarantineDTO]: ...
    async def replay(self, quarantine_id: str, actor: ActorRef) -> ReplayResult: ...
    async def conflicts(self, project_id: str) -> Sequence[ConflictSummaryDTO]: ...
```

Outbound ports:

- `AdapterDispatchPort` — hand an accepted adapter event to the owning workflow/module.
- `WarehouseConflictPort` — read conflict summaries.
- `AuditPort`.
- `SecretStorePort` — resolve secret references (never store raw secrets).

## Use cases and business rules

1. **Register adapter** — validate manifest (required fields, version, allowed direction/write
   mode, component matrix row), store non-secret config, initialize `SyncState`.
2. **Enable/disable** — disabled adapters stop ingesting; data remains; health shows disabled.
3. **Record attempt** — append-only attempt with trigger, timing, result, error class and
   metrics; update `SyncState`; recompute health; emit `sync.status` if changed.
4. **Compute health** — deterministic from state + expected interval + warnings; return reasons,
   not just a status.
5. **Ingest adapter event** — verify HMAC + timestamp (<5 min), idempotency key, payload size;
   quarantine on invalid; dispatch accepted event via port; never parse the payload here.
6. **Quarantine** — store payload reference/hash and reason; retain; expose; allow replay after
   fix; dead-letter after max attempts; alert.
7. **Replay** — idempotent; re-dispatches to the adapter owner; records attempt; never bypasses
   validation.
8. **Coverage** — record supported/generic/total from import reports; show ratio and generic
   list link.
9. **Conflicts** — aggregate from warehouse conflict records; link to the change set/component;
   do not resolve here.
10. **Manual sync** — call the owner’s `sync_now` port if available; otherwise show the trigger
    location.
11. **Retention** — attempts/quarantine retained per policy; audit purge.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/orgs/{orgId}/projects/{projectId}/sync-health` | Per-adapter health |
| `GET` | `/v1/orgs/{orgId}/adapters/{component}/health` | One adapter |
| `GET` | `/v1/orgs/{orgId}/projects/{projectId}/sync-attempts` | History (P1) |
| `GET` | `/v1/orgs/{orgId}/projects/{projectId}/quarantine` | Quarantined payloads |
| `POST` | `/v1/orgs/{orgId}/quarantine/{id}/replay` | Replay after fix |
| `POST` | `/v1/adapters/{component}/events` | Signed adapter webhook |
| `POST` | `/v1/orgs/{orgId}/adapters/{component}/sync` | Trigger sync (if supported) |
| `GET` | `/v1/orgs/{orgId}/projects/{projectId}/conflicts` | Conflict summaries |

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `sync.status` | Health changes | UI, notifications, `git_integration` PR comment |
| `sync.quarantined` | Payload quarantined | UI, audit, ops alert |
| `job.progress` | Adapter job progress | UI |

Temporal workflows (optional in MVP):

- **`ReconcileAdaptersWorkflow`** — periodically recompute health, detect missing heartbeats,
  expire stale conflicts, retry quarantined payloads where safe.
- **`RetryQuarantineWorkflow`** — bounded retry with backoff, then dead-letter.

The module may start with a scheduled job instead of a workflow if the work is simple, but do
not hide retries in an API request.

## Data ownership

Implemented in Postgres schema **`sync`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#sync).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `sync.adapter_manifests` | `AdapterRegistration` | `AdapterRegistrationRow` (PK `id`) | `(component, contract_version)` |
| `sync.adapter_states` | `AdapterState` | `AdapterStateRow` (PK `id`) | `(project_id, component)` |
| `sync.quarantine_items` | `QuarantineItem` | `QuarantineItemRow` (PK `id`) | — |
| `sync.sync_attempts` | `SyncAttempt` | `SyncAttemptRow` (PK `id`) | — |

## Dependencies and collaboration

- **Consumes:** `projects` (scope), `warehouse` (conflict summaries), `audit`, adapter owners
  for dispatch (through ports).
- **Exposed to:** `ui_schema`/project home, `mcp`/agents (health), `git_integration` (status in
  PR comments), adapter modules (record attempts), API.
- **Never:** calls scanner/importer internals directly; writes graph/evidence/versions; owns
  secrets in plaintext.
- **Flow:** adapter/worker → `SyncFacade.record_attempt` → health → event → UI. Webhook →
  `sync` verify/quarantine/dispatch → owning module workflow → record result.

## Invariants and security

- Health is computed from durable records, not in-memory counters.
- Every attempt is attributable and immutable.
- Quarantine never loses the payload; replay is explicit and audited.
- HMAC verification, timestamp window, idempotency key and payload size limit are mandatory.
- Secrets are references only; no plaintext tokens in manifests/config/logs.
- Tenant scope on all reads/writes; cross-tenant 404.
- No silent success: a run with warnings is `degraded`, not `healthy`.
- Health freshness ≤ 60 s after a condition changes (SLO).
- The component matrix is the allowlist; unknown adapters cannot be enabled.

## Testing focus

- Health computation for each status and boundary (2×/3× interval, warnings, retries).
- Attempt recording idempotency and ordering; server time wins.
- Webhook: valid/invalid HMAC, stale timestamp, replay, duplicate key, oversize payload.
- Quarantine: retention, payload hash, replay idempotency, dead-letter.
- Coverage math and generic list link.
- Conflict summary reflects warehouse state, not a duplicate source.
- Enabled/disabled behavior; no ingestion while disabled.
- Tenant isolation; secret references never resolved into logs.
- Reconciliation workflow: detects stale/missing heartbeat, no duplicate events.

## Open questions / next steps

1. **Read model vs orchestrator** (D12): keep `sync` as a registry/read model; do not centralize
   workflows here.
2. **Heartbeat source:** explicit adapter heartbeat vs inferred from attempts. Inferred is
   simpler; some adapters are push-only.
3. **Failure thresholds:** exact retry counts/backoff per failure behavior; align with product
   SLOs.
4. **Replay semantics:** full re-ingest vs replay only validation; depends on adapter
   idempotency.
5. **Conflict summaries:** duplicate read model vs query warehouse on demand. Start on-demand if
   cheap; materialize later.
6. **Secrets store:** platform secret manager choice; local dev uses env/dummy values.
7. **Adapter registry admin UI:** manifest registration is admin-only; define who can enable.
8. **Expected intervals:** per adapter config or global defaults; store explicitly per
   registration.

## Related

- [Manifests](manifests/README.md)
- [Modules index](../README.md) · [Warehouse](../warehouse/README.md) · [Terraform](../terraform/README.md)
- [Sync contracts §5–§8](../../../../docs/product_context/08-architecture-sync-contracts.md#5-adapter-contract)
- [PRD WH-6](../../../../docs/product_context/06-prd-v3.md)
- [Backend architecture](../../../docs/architecture.md)
