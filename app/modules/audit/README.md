# `audit` module

> **Status: MVP implemented (M-AUD-01, 1 Dec 2026).** Append from every module, owner/admin query,
> `AuditPort` for agents/MCP. Export, retention/legal hold and hash chains are still *(target)*.

### What is live

| Piece | Where |
| --- | --- |
| Contract (shared kernel) | `app/shared/audit.py`: `AuditTrail.record(AuditEntry)`, closed `AuditAction` taxonomy, `AuditOutcome` |
| Redaction (pure) | `domain/redaction.py`: secret-looking keys and values masked, strings ≤512, depth ≤4, ≤50 items, ≤8 KB |
| Service | `application/services.py`: `AuditService.record` (same session as the action → fail closed; `request_id` from the request context; optional idempotency key), `query` |
| API | `GET /v1/orgs/{org}/audit?projectId=&actor=&action=&subjectType=&subjectId=&from=&to=&cursor=&limit=` — owner/admin, or a token with `admin`; project-pinned tokens must filter by their project |
| Port | `ports/inbound.py` (`AuditPort` = `AuditTrail`); `app/api/deps.py`: `get_audit_port`, `build_audit_port(session)` |

**Audited actions:** `change_set.applied|rejected|conflicted`, `conflict.resolved`,
`proposal.created|accepted|rejected`, `token.created|revoked` (no secret; a no-op revoke is not
logged), `import.started|finished`, `export.started`, `terraform_plan.drafted|approved`, `scan.started`,
`finding.waived|waiver_revoked|fix_proposed`. Reserved for Adel/Git: `mcp.tool_call`, `agent.run`,
`agent.tool_call`, `git.webhook`. The outcome is stored in `detail.outcome` (no migration).

Owns the **append-only audit log** of security- and trust-relevant actions: authentication,
membership/role changes, change sets and approvals, exports, adapter events, admin actions and
data lifecycle operations.

## Why it exists

The warehouse must answer, with evidence: **who did what, to which resource, when, from where,
and with what outcome**. This is a product requirement ([WH-8](../../../../docs/product_context/06-prd-v3.md),
[CO-2](../../../../docs/product_context/06-prd-v3.md)), not a debugging convenience. Audit is
also how the system remains defensible when a field is overwritten, a proposal is approved or a
version is restored.

Audit is not application logging: logs are for operators and may be sampled/rotated; audit
records are durable, attributable and retained.

## Responsibilities

- Record immutable **audit events** for:
  - authentication success/failure, token creation/revocation,
  - organization/member/role changes,
  - change-set submission, validation, approval, rejection, apply, conflict,
  - proposal creation/accept/reject,
  - version creation/restore/export,
  - adapter events/quarantine/replay,
  - admin actions (project/architecture archive, retention purge, policy changes).
- Store: event ID, timestamp (server), actor (type/id/org), action, target type/ID, project/
  architecture, outcome, request ID, IP/user-agent (where appropriate), and safe metadata.
- Provide query by org/project/actor/action/time with cursor pagination.
- Provide export (CSV/JSON) for compliance, with authorization and rate limits.
- Support retention/legal hold; purge only by explicit policy, with a purge event.
- Optionally maintain a hash chain or signed batches for tamper evidence.
- Redact secrets/PII; never store tokens, passwords, raw plan values or cloud credentials.
- Guarantee append-only behavior at the database level (no update/delete in normal operation).

## Boundaries (what it does not do)

- **Does not contain business logic.** It records facts and exposes queries; no graph/version/
  evidence mutations.
- **Does not decide authorization or approvals.** It records the outcome; the owning module
  enforces.
- **Is not application logging/metrics/tracing.** Use structlog/metrics for operations; audit is
  a product record.
- **Does not store full request/response payloads** or customer secrets. Store safe summaries
  and IDs.
- **Does not own the entities it references.** It stores IDs/snapshots of actor/target; it does
  not query other modules' tables for write decisions.
- **Does not allow editing or deleting individual events.** Corrections are new events; only a
  policy-driven purge/retention process removes data.
- **Does not expose cross-tenant audit data.** Every query is scoped by org/project and role.
- **Does not become an analytics warehouse.** Reporting can read it; heavy analytics belongs in
  a separate store.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `AuditEvent` | Immutable record | `aud_…`; append-only; server timestamp; stable action code |
| `AuditAction` | Action taxonomy | e.g. `auth.login`, `member.role_changed`, `changeset.applied`, `version.restored` |
| `ActorRef` | Who | `{type: user|agent|ci|system, id, org_id, display?}`; no secrets |
| `TargetRef` | What | `{type, id, name?}`; may be soft-deleted later |
| `Outcome` | `success`, `failure`, `denied` | Never ambiguous |
| `RequestContext` | Correlation | `request_id`, IP, user agent; privacy-reviewed |
| `Metadata` | Safe details | Before/after summary, paths, reason; no secrets/large payloads |
| `RetentionPolicy` | How long | Per plan/org; legal hold; default 12 months |
| `AuditExport` | Export job | Scoped, authorized, time-limited URL |

### Event shape (target)

```json
{
  "id": "aud_01J8...",
  "ts": "2026-11-27T12:00:00Z",
  "action": "changeset.applied",
  "outcome": "success",
  "actor": { "type": "user", "id": "usr_...", "org_id": "org_..." },
  "target": { "type": "architecture", "id": "arc_..." },
  "projectId": "prj_...",
  "requestId": "req_...",
  "metadata": {
    "changeSetId": "cs_...",
    "revision": 42,
    "versionId": "ver_...",
    "paths": ["/components/cmp_.../config/overrides/multi_az"]
  }
}
```

Rules:

- `ts` is server time (UTC), not client time.
- `action` and `outcome` use a closed, versioned taxonomy.
- `metadata` is small and redacted; no tokens, secrets, raw request bodies or full graph.
- The event references objects by stable ID; it does not embed the graph.
- Failed/denied attempts are audited too (important for security).
- IP/user-agent are optional and privacy-reviewed; do not store more than needed.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Query/export schemas | stub |
| `application/services.py` | Append/query/export/retention | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | `AuditEvent` | implemented |
| `domain/value_objects.py` | Action, outcome, retention | implemented |
| `domain/repositories.py` | Append/query repository port | stub |
| `ports/inbound.py` | Audit facade | stub |
| `ports/outbound.py` | Clock/ID/export storage (minimal) | stub |
| `infrastructure/` | Append-only ORM/repository, export | stub |
| `adapters/` | None expected | empty |

## Public contract (target)

```python
class AuditFacade(Protocol):
    async def append(self, event: AuditEventInput) -> AuditEventDTO: ...
    async def query(self, query: AuditQuery, actor: ActorRef) -> Page[AuditEventDTO]: ...
    async def export(self, cmd: AuditExportRequest, actor: ActorRef) -> AuditExportDTO: ...
```

`append` should be callable through an outbound port/adapter from any module, or by consuming
events from the outbox. Prefer a transactional append when the audited action commits (e.g.
change-set apply) so the audit record cannot be lost; otherwise consume an outbox event with
idempotency.

## Use cases and business rules

1. **Append event** — validate action/outcome/target; redact; write once; idempotent by event/
   action key; never update.
2. **Append from a domain event** — map event types to audit actions; dedupe by event ID; do not
   audit every read (only security/trust-relevant actions).
3. **Query** — scoped by org/project; filters actor/action/target/time; cursor pagination;
   stable ordering `(ts, id)`.
4. **Export** — authorized admin/owner; bounded time range; async job for large exports; signed
   URL; audit the export itself.
5. **Retention** — apply policy; legal hold wins; purge emits a purge event; no silent deletion.
6. **Tamper evidence** (optional) — hash chain/signature per batch; verification job; alert on
   mismatch.
7. **Failure handling** — if audit append fails for a security-critical action, the action must
   fail closed where the product requires it (e.g. change-set apply). Document per action.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/orgs/{orgId}/audit?projectId=&actor=&action=&from=&to=` | Query audit events |
| `POST` | `/v1/orgs/{orgId}/audit/exports` | Start an export |
| `GET` | `/v1/orgs/{orgId}/audit/exports/{id}` | Export status/URL |

Admin/owner only for exports; viewers may see a limited project-scoped view if product allows.
The exact authorization matrix must be explicit and tested.

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `audit.appended` | Optional internal notification | security/monitoring (not business modules) |

No Temporal workflow is required for appends. Exports and retention purges can be short
workflows/jobs with audit records. If a workflow performs a privileged action, it must append an
audit event in the same activity/transaction boundary.

## Data ownership

Implemented in Postgres schema **`audit`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#audit).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `audit.events` | `AuditEvent` | `AuditEventRow` (PK `id`) | — |

## Dependencies and collaboration

- **Consumes:** none (append-only; optionally consumes outbox events).
- **Exposed to:** every module (append), API/UI (query/export), admin tooling.
- **Never:** writes other modules' tables; lets modules mutate audit rows; stores secrets.
- **Pattern:** modules call `AuditPort.append(...)` through an adapter inside the action's
  transaction, or publish an outbox event and let an audit consumer append idempotently.

## Invariants and security

- Append-only; no update/delete in normal operation.
- Server timestamp; client timestamps are hints only.
- Every event is attributable to an actor and target; `system` is allowed but explicit.
- No secrets, tokens, passwords, raw plan values or cloud credentials in metadata/logs.
- Tenant isolation on query/export; cross-tenant 404; admin-only export.
- Audit failures for security-critical actions fail closed (document per action).
- Retention/purge is explicit, authorized and itself audited; legal hold wins.
- Export URLs are short-lived and scoped; exports are themselves audited.
- Query is paginated and rate-limited; no unbounded scans.

## Testing focus

- Append-only enforcement (DB permissions/triggers) and no update/delete paths.
- Required fields/action taxonomy; redaction of secrets; metadata size limits.
- Idempotency by event key; duplicate event delivery does not duplicate audit rows.
- Query filters/pagination/ordering; tenant isolation; role matrix.
- Export: authorization, range limits, signed URL expiry, audit of export.
- Retention/legal hold; purge event; no silent loss.
- Fail-closed behavior for change-set apply if audit append fails.
- Tamper-evidence verification (if implemented).

## Open questions / next steps

1. **Synchronous vs event-sourced append:** for change-set apply, append in the same transaction
   (fail closed) is safer; for adapter/health events, outbox consumption is fine. Decide per
   action.
2. **Action taxonomy:** publish a versioned enum; avoid free-form strings.
3. **PII:** IP/user-agent retention and privacy policy; maybe hash/truncate.
4. **Tamper evidence:** hash chain/signing adds complexity; required for enterprise? Decide.
5. **Retention:** plan-based periods and legal hold; align with data-layer/retention policy.
6. **Read access:** who can view audit (owner/admin only vs project viewers)?
7. **Analytics:** export to a warehouse later; do not add heavy reporting queries here.
8. **Audit of reads:** generally no; only sensitive reads (e.g. evidence export) if required.

## Related

- [Modules index](../README.md) · [Backend overview](../../../README.md)
- [PRD WH-8/CO-2](../../../../docs/product_context/06-prd-v3.md)
- [Sync contracts §12 security](../../../../docs/product_context/08-architecture-sync-contracts.md#12-security-and-tenancy)
- [Backend architecture](../../../docs/architecture.md)
