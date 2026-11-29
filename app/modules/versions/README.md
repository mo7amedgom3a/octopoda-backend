# `versions` module

> **Status: implemented (29 Nov 2026) — M-VER-01.** One version per applied change set, created by
> the warehouse **inside** the apply transaction (`VersionsPort.record_version`). History, a graph
> rebuilt from the manifest, `diff?from=&to=` and restore-as-proposal are live: 5 routes, 8 unit +
> 7 integration tests. `version_evidence` and `share_links` stay for P5/RE-1.

Owns **immutable versions** of an architecture: the frozen graph snapshot, its hash, the change
set and actor that produced it, the decision record, Git commit link and evidence references.

## Why it exists

The warehouse must answer “what did this architecture look like at v1.4, who changed it, why,
and what did the evidence say?”. A version is the unit of audit, comparison, restore, export
and release. Versions are **append-only**: a correction is a new version, never an edit.

Product references: [WH-4](../../../../docs/product_context/06-prd-v3.md),
[I7](../../../../docs/product_context/08-architecture-sync-contracts.md#2-warehouse-invariants),
[08 §3.6](../../../../docs/product_context/08-architecture-sync-contracts.md#36-versions).

## Responsibilities

- Create a version when a change set is applied and a version is requested: assign a
  monotonically increasing number/label, freeze the graph snapshot, compute a content hash.
- Store the snapshot in object storage and the pointer/hash/metadata in Postgres.
- Link the version to:
  - the architecture and project/org scope,
  - the applied change set and base version,
  - the actor and timestamp,
  - an optional Git commit SHA,
  - a decision record (summary, rationale, approver),
  - evidence refs/summary (findings counts, cost estimate, proof status later).
- List/get versions; serve a version’s graph snapshot; compute a diff between two versions
  (added/changed/removed components and edges, plus evidence/cost deltas where available).
- Support restore: provide the snapshot/routing metadata to `warehouse`, which creates a
  **proposal**; this module never applies the restore.
- Verify snapshot integrity on read (hash) and fail closed on corruption.
- Enforce immutability and retention; never delete a version referenced by an audit/version
  chain except by retention policy.
- Emit `version.created`.

## Boundaries (what it does not do)

- **Does not mutate the graph.** It receives a snapshot from `warehouse`; it never writes
  components/edges or applies change sets.
- **Does not create or edit evidence.** Evidence is appended by `evidence`; versions store refs
  and display summaries.
- **Does not own layout.** Layout is presentation and not semantically versioned.
- **Does not render HCL/DSL.** `terraform`/`dsl` read a version snapshot.
- **Does not restore in place.** Restore is always a proposal, orchestrated by `warehouse`.
- **Does not own Git commits or PRs.** `git_integration` links commits; versions stores the SHA.
- **Does not decide approvals.** It records the decision; approval policy belongs to the
  workflow/warehouse.
- **Does not hard-delete history** without an explicit retention job and audit.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `Version` | Immutable architecture snapshot record | `ver_…`; per-architecture monotonic number; immutable |
| `VersionNumber` | Human label (`1`, `v1.4`) | Unique per architecture; never reused |
| `GraphHash` | SHA-256 of canonical graph JSON | Stable ordering; verified on read |
| `SnapshotRef` | Object-store pointer | `s3://bucket/key` + hash + size; not inline for large graphs |
| `DecisionRecord` | Why/approval | `{summary, rationale, approvedBy, at}`; optional but recommended |
| `VersionDiff` | Comparison | Added/changed/removed components/edges + optional evidence/cost deltas |
| `EvidenceSummary` | Frozen evidence counts/cost refs | Counts by severity; estimate ref; not the source of evidence |
| `CommitRef` | Git commit | Provider, SHA, branch/tag; optional |
| `RestoreRequest` | Intent to restore | References source version + target head; always a proposal |
| `RetentionPolicy` | Retention/legal hold | Per plan/org; no silent loss |

### Version lifecycle

```mermaid
stateDiagram-v2
    [*] --> creating: apply requested version
    creating --> frozen: snapshot written + hash verified
    frozen --> superseded: newer head exists (still readable)
    frozen --> restored_into_new: restore proposal accepted
    frozen --> purged: retention policy (audited)
```

There is no `edited` state. If a snapshot write fails, the version is not committed; the change
set apply must fail closed or enter an explicit recovery state (see ADR D4).

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` (no workflows registered yet) | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Version/diff schemas | stub |
| `application/services.py` | Create/list/get/diff/restore | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | `Version`, decision record | implemented |
| `domain/value_objects.py` | Number, hash, snapshot ref | implemented |
| `domain/repositories.py` | Version repository port | stub |
| `ports/inbound.py` | Versions facade | stub |
| `ports/outbound.py` | Object storage, projects, audit | stub |
| `infrastructure/` | ORM, mapper, repository | stub |
| `workflows/` | Empty stubs (no long job needed in MVP) | stub |

## Public contract (target)

```python
class VersionsFacade(Protocol):
    async def create_version(self, cmd: CreateVersion) -> VersionDTO: ...
    async def list_versions(
        self, architecture_id: str, cursor: str | None, limit: int
    ) -> Page[VersionSummaryDTO]: ...
    async def get_version(self, version_id: str) -> VersionDTO: ...
    async def get_snapshot(self, version_id: str) -> GraphSnapshotDTO: ...
    async def diff(self, from_version: str, to_version: str) -> VersionDiffDTO: ...
    async def prepare_restore(self, version_id: str) -> SnapshotRefDTO: ...
```

`CreateVersion` receives the already-serialized snapshot/hash from `warehouse` (or a reference
to a staging object), the change set ID, actor, decision record and commit SHA. This keeps
`versions` independent of warehouse internals and avoids a dependency cycle.

Outbound ports: `ObjectStorePort` (S3), `ProjectsScopePort`, `AuditPort`.

**Also exposed (P6):** `VersionSnapshots.snapshot(org, arch, version)` returns the version plus the
immutable component/connection documents it points at. The terraform exporter uses it; the method
performs the tenancy check itself because the caller (the composition root) has already authorized
the request.

## Use cases and business rules

1. **Create version**
   - Called by warehouse after validation/apply, within the agreed transaction boundary.
   - Idempotent by `changeSetId`; retrying returns the existing version, never a duplicate.
   - Assign the next number atomically (`architecture_id` scope); unique constraint is the
     source of truth.
   - Canonicalize the graph JSON (sorted keys/stable order), compute SHA-256, write the snapshot
     to S3, verify, then commit the version row.
   - Link evidence summary/refs supplied by the caller; do not query/aggregate evidence itself
     if that creates a dependency. A read model may join later.
   - Emit `version.created` after commit.
2. **List/get**
   - Cursor paginated, newest first by number.
   - `get` returns metadata; `get_snapshot` returns the graph (or a signed URL for large graphs).
   - Verify the hash before returning; on mismatch, fail with a stable corruption code and alert.
3. **Diff**
   - Compare two snapshots (any two versions in the same architecture).
   - Components: added/changed/removed by ID; include field-level changes where safe.
   - Edges: added/changed/removed.
   - Optionally include cost/finding deltas from stored summaries; never recompute evidence here.
   - Deterministic ordering; large diffs paginated or summarized.
4. **Restore**
   - Validate source belongs to the same architecture/org.
   - Return the snapshot ref to warehouse; warehouse builds a restore proposal against the
     current head. If the head has diverged, the proposal shows the diff; no overwrite.
5. **Retention/purge**
   - Only by explicit policy/legal hold; audit the purge; never break an audit chain silently.
   - Prefer soft-hide/anonymize over delete for customer retention requests.
6. **Commit link**
   - Store the SHA and provider; verify format; do not fetch Git data here.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/versions` | List versions (cursor) |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/versions/{versionId}` | Version metadata |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/versions/{versionId}/graph` | Frozen graph |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/diff?from=&to=` | Diff |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/versions/{versionId}/restore` | Restore as proposal (warehouse orchestrates) |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/versions/{versionId}/evidence` | Version evidence (optional read model) |

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `version.created` | Version committed | UI, audit, evidence, Git/PR comments, MCP/agents |

No Temporal workflow is required in the MVP. If snapshot serialization/upload for 150+
components becomes expensive, move it to a short activity while keeping the request semantics
(the change set apply must still fail closed if the snapshot cannot be committed). Workflow
files are placeholders.

## Data ownership

Implemented in Postgres schema **`versions`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#versions).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `versions.share_links` | `ShareLink` | `ShareLinkRow` (PK `id`) | `(token_hash)` |
| `versions.version_evidence` | `VersionEvidence` | `VersionEvidenceRow` (PK `version_id, evidence_id`) | — |
| `versions.versions` | `Version` | `VersionRow` (PK `id`) | `(architecture_id, seq)` |

## Dependencies and collaboration

- **Consumes:** `projects` (scope), object storage, audit.
- **Exposed to:** `warehouse` (create snapshot / prepare restore), `terraform` (export a
  version), `dsl` (print a version), `evidence` (version refs), `git_integration` (link commit /
  PR), `agents`/`mcp` (read), `ui_schema` (history/diff).
- **Never:** calls `warehouse` to apply or mutate; writes graph tables; owns layout; executes
  scanners.
- **Cycle avoidance:** `warehouse → versions` for creation/read; versions does not call back.
  Restore is orchestrated by warehouse using a version snapshot.

## Invariants and security

- Versions are immutable: no update/delete of frozen rows in normal operation.
- Numbers are monotonic per architecture and unique; never reused after purge.
- Snapshot hash is verified on read; corruption fails closed and is alerted.
- Restore never overwrites the head; it always creates a proposal.
- Tenant scope: version belongs to exactly one architecture/project/org; cross-tenant 404.
- Decision records and approvals are attributable; no anonymous approval.
- Snapshots contain sanitized `plan.json`-derived data only; no secrets or cloud credentials.
- Retention/purge is explicit and audited; legal hold wins.
- Signed artifact URLs are short-lived; no public snapshot buckets.

## Testing focus

- Immutability: update/delete attempts fail; a new version is the only change.
- Monotonic numbering under concurrency (unique constraint + retry).
- Idempotency by change set: retry returns the same version.
- Canonicalization: same graph → same hash regardless of insertion order.
- Snapshot write/read + hash verification; corruption detected.
- Diff: add/remove/change components and edges, deterministic output, no false renames.
- Restore: always a proposal; divergent head handled; source version preserved.
- Tenant isolation and cross-architecture version access.
- Pagination and ordering.
- Retention/purge audit (when implemented).

## Open questions / next steps

1. **Transaction boundary** (D4): is the snapshot write before or inside the DB transaction? How
   do we recover an orphaned snapshot/version? Decide and test.
2. **Snapshot format:** canonical JSON (recommended) vs a binary/protobuf encoding; hash
   stability is the priority.
3. **Where does `head_version_id` live?** `projects` or `versions`? One writer (D3).
4. **Evidence summary ownership:** pass it in from warehouse/evidence vs versions aggregates on
   read. Avoid a cycle; a read model may join.
5. **Diff scope:** field-level config diffs vs component-level summary in MVP. Start with
   component/edge add/change/remove + counts; field detail later.
6. **Restore endpoint owner:** this module or warehouse? The product route is under
   architectures/versions; implement the orchestration in warehouse and document the handoff.
7. **Retention:** plan-based retention and legal hold need product input.
8. **Snapshot encryption:** SSE-S3/SSE-KMS; key management later.

## Related

- [Modules index](../README.md) · [Warehouse](../warehouse/README.md) · [Evidence](../evidence/README.md)
- [Sync contracts §3.6](../../../../docs/product_context/08-architecture-sync-contracts.md#36-versions)
- [API/data structures: Version](../../../../docs/product_context/api-data-structure.md)
- [Backend architecture](../../../docs/architecture.md)
