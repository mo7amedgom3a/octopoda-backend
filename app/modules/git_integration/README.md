# `git_integration` module

> **Status: phase 1 implemented (1 Dec 2026) — mocked repository sync.** Plan and decisions:
> [PLAN.md](PLAN.md). Phase 2 (GitHub App webhooks, posting the PR comment) is designed, not built.

### What is live (phase 1)

| Piece | Where |
| --- | --- |
| Mock repo source: `octopoda-examples/<dir>` → `examples/<dir>` (Terraform files only, content-SHA "commit") | `infrastructure/mock_source.py` (`RepoSource` port — the GitHub App source plugs in here) |
| Binding (admin): `POST/GET/DELETE /v1/architectures/{a}/git/repository`; `GET /v1/git/sources` | `application/services.py`, migration `0008` (`git.repositories.architecture_id`) |
| Sync: `POST /v1/architectures/{a}/git/syncs` (Idempotency-Key, 202), `GET …/git/syncs`, `GET /v1/orgs/{org}/git/syncs/{id}` | `application/runner.py` — fetch → **one sandbox pass** (scanners on the repo HCL + credential-free `terraform plan`) → `PlanImportPort.import_plan` (proposal) → diff + cost delta → `ci_syncs.report` |
| PR comment markdown (what phase 2 posts): `GET /v1/orgs/{org}/git/syncs/{id}/comment` | `domain/report.py` (pure renderer, verdict, component diff) |
| PR comment for a version range: `GET /v1/architectures/{a}/pr-comment?from=&to=` (`ver_…`, `3` or `v3`) → `{markdown, report}`; no binding needed | `application/range_comment.py`: versions (`VersionLookup` + snapshots) → component/connection diff by handle; evidence `FindingsDeltaPort` → new/fixed; latest estimate per version → cost |
| Sync Health `github` adapter ("Git repository"), audit `git.repository_connected/disconnected`, `git.sync_started/finished`, events `git.sync.completed/failed` | |

A failed plan still stores the scanner findings; cost/diff failures are report notes, not failures.
Repo-scan findings are evidence with `version_id = null` (run trigger `repo-sync`).

Owns the **GitHub loop**: connect a repository, receive CI/webhook events, trigger imports,
comment on pull requests with the architecture impact, and open PRs from accepted proposals.
Git remains the place where changes are reviewed and merged; Octopoda never pushes to `main`
and never receives cloud credentials.

## Why it exists

Engineers who never open Octopoda must still keep the warehouse current. The Git loop makes
that true:

```
push/PR → import plan → proposal/diff → PR comment → merge → version
Octopoda proposal → patch/branch → PR → human review → merge → version
```

Product references: [GI-1…GI-5](../../../../docs/product_context/06-prd-v3.md),
[08 §6–§9](../../../../docs/product_context/08-architecture-sync-contracts.md#6-sync-lifecycle),
[high-level §6](../../../../docs/product_context/high-level.md).

## Responsibilities

- Manage **GitHub App / CI action** connection metadata and repository binding (non-secret).
- Receive signed webhooks and artifact uploads from the customer's pipeline:
  - push / pull request events,
  - `plan.json` (sanitized) upload,
  - workflow run status.
- Verify webhook HMAC-SHA256, timestamp (<5 min), idempotency key and payload size.
- Deduplicate deliveries and persist a webhook delivery record.
- Map repo/branch/commit/root to the project/architecture; reject unknown or unauthorized
  bindings.
- Trigger `terraform` import and (optionally) `evidence` runs through their inbound ports.
- Post **PR comments** with:
  - diagram/component diff,
  - cost delta,
  - findings delta,
  - sync status and links to the warehouse.
- Turn an accepted proposal into a **patch/branch and PR** using the customer's token; never
  push to the default/main branch.
- On merge to main, ensure a version linked to the commit SHA exists (after the change set is
  accepted).
- Report adapter health/attempts to `sync`.
- Keep tokens scoped, short-lived and revocable; never store them in logs or manifests.

## Boundaries (what it does not do)

- **Does not hold cloud credentials.** No AWS/GCP/Azure keys; the action runs in the customer's
  CI.
- **Does not run `terraform plan/apply`.** The customer's CI runs Terraform; this module ingests
  results.
- **Does not write the graph.** It triggers imports/proposals; `warehouse` applies.
- **Does not own the importer/exporter or evidence.** It delegates to `terraform`/`evidence`.
- **Does not push to `main`/default branch.** Only a proposal branch/PR; the human merges.
- **Does not act as the CI runner.** It receives results and opens PRs through the GitHub API.
- **Does not support GitLab in the MVP** (P2 parity).
- **Does not store webhook secrets in plaintext** in the database/UI; use the platform secret
  store or a scoped secret reference.
- **Does not resolve architecture conflicts.** It displays them and links to the change
  set/proposal.
- **Does not own versions.** It links a commit SHA and requests a version; `versions` owns it.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `GitConnection` | Installed GitHub App / CI connection | Org/project scoped; installation id; non-secret metadata |
| `RepoBinding` | Repo ↔ project/architecture | `{provider, fullName, root, defaultBranch}`; one per project in MVP |
| `GitProvider` | `github` | GitLab later |
| `WebhookDelivery` | Received event | Unique delivery id; payload hash; status; replay-safe |
| `CommitRef` | Commit identity | `{sha, branch, prNumber?, author?}`; SHA format validated |
| `PullRequest` | Octopoda-created/updated PR | `{number, nodeId, head, base, status, url}`; head ≠ default branch |
| `PrComment` | Comment payload | `{prNumber, commentId, payload, postedAt}`; idempotent update |
| `ProposalPatch` | Exportable change | Patch/branch contents from a proposal; no secrets |
| `WorkflowRun` | CI run status | `{runId, conclusion, commitSha, artifacts}` |
| `RepoScope` | Resolved target | `{org, project, architecture, root, defaultBranch}` |

### Webhook handling

```mermaid
sequenceDiagram
    autonumber
    participant GH as GitHub
    participant API as git_integration
    participant SYN as sync
    participant TF as terraform
    participant WH as warehouse
    participant EV as evidence

    GH->>API: POST webhook + X-Hub-Signature-256
    API->>API: verify HMAC + timestamp + size
    API->>API: dedupe delivery id
    API->>SYN: record attempt (inbound)
    API->>API: resolve repo → project/architecture
    alt plan artifact / push
        API->>TF: start import (repo, commit, root)
        TF->>WH: proposal
        TF-->>API: import report / proposal diff
        API->>EV: (optional) run evidence
        EV-->>API: deltas
        API->>GH: PR comment
    else merged to main
        API->>WH: ensure accepted change set / version
        API->>SYN: success
    end
```

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` (workflows not registered yet) | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Webhook/PR request/response | stub |
| `application/services.py` | Connection, webhook, PR comment, proposal PR | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | Connection, delivery, PR, comment | implemented |
| `domain/value_objects.py` | Repo ref, commit SHA, signature, PR number | implemented |
| `domain/repositories.py` | Connection/delivery/PR repositories | stub |
| `ports/inbound.py` | Git facade | stub |
| `ports/outbound.py` | Terraform/warehouse/evidence/versions/sync/GitHub API/storage | stub |
| `infrastructure/` | Persistence, GitHub client | stub |
| `workflows/` | Webhook/PR workflows + activities | stub |
| `adapters/` | Module adapters | empty |

## Public contract (target)

```python
class GitFacade(Protocol):
    async def ingest_webhook(self, request: WebhookRequest) -> WebhookResult: ...
    async def connect_repo(self, cmd: ConnectRepo) -> GitConnectionDTO: ...
    async def get_connection(self, project_id: str) -> GitConnectionDTO | None: ...
    async def comment_on_pr(self, pr: PullRequestRef, payload: PrCommentPayload) -> None: ...
    async def open_proposal_pr(self, proposal_id: str, actor: ActorRef) -> PullRequestDTO: ...
    async def record_ci_result(self, result: CiResultInput) -> None: ...
```

Outbound ports:

- `TerraformPort` — start import/export.
- `WarehousePort` — read proposal/diff; ensure change set/version.
- `EvidencePort` — deltas for PR comment.
- `VersionsPort` — commit-linked version lookup.
- `SyncPort` — record health/attempt.
- `GitHubPort` — app auth, comments, branches/PRs (infrastructure adapter).
- `ArtifactStorePort` — patches/logs if large.
- `SecretStorePort` — installation tokens/webhook secrets (references only).

## Use cases and business rules

1. **Connect repository** — install GitHub App or register CI action; store non-secret metadata;
   verify access with a short-lived token; bind to a project; one binding per project in MVP.
2. **Verify webhook** — HMAC-SHA256, constant-time compare, timestamp <5 min, payload <10 MB;
   reject invalid with 401/413 and no state change.
3. **Deduplicate** — unique delivery ID; replay returns the original result; no duplicate
   imports/comments.
4. **Resolve scope** — map `repository.full_name` + branch + commit to a project/architecture;
   if unknown/disabled, record and return 202/ignored (no data leak).
5. **Import on push/PR** — start a `terraform` import with origin `ci`, commit SHA and root;
   always a proposal; never apply.
6. **PR comment** — after import/evidence, post/update one comment (idempotent per PR/version):
   component diff, cost delta, findings delta, sync status, links. On failure, post a clear
   error/partial result rather than staying silent.
7. **Merge to main** — ensure the accepted change set created a version linked to the commit;
   if the change set is missing/conflicting, surface it (no silent version without evidence).
8. **Proposal to PR** — generate a patch/branch from an accepted/proposed change set; open a PR
   with a body listing changes, impact and evidence; never target `main` directly for the push,
   and never force-push.
9. **CI result** — record success/failure of the action; update sync state; do not treat a
   failed CI run as a successful sync.
10. **Disconnect** — revoke/disable; stop ingesting; retain history; no data deletion without
    policy.
11. **Token hygiene** — installation tokens are short-lived, scoped and never persisted in
    plaintext; log only IDs.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/adapters/github/events` | GitHub webhook (HMAC, no org in path) |
| `POST` | `/v1/orgs/{orgId}/projects/{projectId}/git/connect` | Connect/bind repo |
| `GET` | `/v1/orgs/{orgId}/projects/{projectId}/git` | Connection status |
| `DELETE` | `/v1/orgs/{orgId}/projects/{projectId}/git` | Disconnect |
| `POST` | `/v1/orgs/{orgId}/proposals/{proposalId}/pull-request` | Open a proposal PR |
| `POST` | `/v1/ci/results` | CI action result upload (or via webhook) |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/exports/{exportId}/pr` | Attach an export to a PR (P1) |

Webhook path must be public but signature-verified, rate-limited and size-limited. Never put a
secret in the query string.

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `git.sync.completed` | Import/comment cycle done | UI, `sync` |
| `git.sync.failed` | Retry exhausted | UI, `sync`, audit |
| `pull_request.opened` | Proposal PR created | UI, audit |
| `pull_request.updated` | Comment/PR state | UI |

Temporal workflows:

- **`GitHubWebhookWorkflow`** — resolve → import → evidence (optional) → comment → record.
  Activities: verify/resolve (API boundary), start import, post comment, record attempt.
- **`ProposalPullRequestWorkflow`** — render patch → create branch → open PR → comment. All
  GitHub calls in activities with retries.
- **`MergeVersionWorkflow`** (optional) — ensure version for a merged commit if the change set
  was accepted asynchronously.

Webhook handlers should acknowledge quickly (202) and do work in the workflow.

## Data ownership

Implemented in Postgres schema **`git`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#git).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `git.ci_syncs` | `CiSync` | `CiSyncRow` (PK `id`) | — |
| `git.pr_comments` | `PrComment` | `PrCommentRow` (PK `id`) | — |
| `git.pull_requests` | `PullRequest` | `PullRequestRow` (PK `id`) | — |
| `git.repositories` | `Repository` | `RepositoryRow` (PK `id`) | `(project_id, provider, full_name, root_path)` |
| `git.webhook_deliveries` | `WebhookDelivery` | `WebhookDeliveryRow` (PK `id`) | `(provider, delivery_id)` |

## Dependencies and collaboration

- **Consumes:** `projects` (scope/repo), `terraform` (import), `warehouse` (proposal/diff),
  `versions` (commit link), `evidence` (deltas), `sync` (health), GitHub API, storage.
- **Exposed to:** external GitHub/CI; UI for connection/PR status; `sync` accepts its health
  reports.
- **Never:** writes graph/versions/evidence; runs Terraform; holds cloud credentials; pushes to
  main.
- **Flow:** GitHub → webhook → `git_integration` → `terraform` import → `warehouse` proposal →
  comment; accepted proposal → `git_integration` PR.

## Invariants and security

- Zero cloud credentials in the backend, action or sandbox.
- Webhook HMAC + timestamp + size + idempotency; reject stale/replayed payloads.
- No push to `main`/default; PRs only; no force-push.
- Installation tokens short-lived, least privilege, never logged/persisted in plaintext.
- Tenant scope on every connection/delivery/PR; unknown repo → no data leakage.
- Provider payloads are untrusted; validate shapes, never execute or interpolate them into
  commands/HTML.
- PR comments contain no secrets/account IDs; sanitized plan data only.
- Retries are idempotent (update the same comment, reuse the same delivery).
- A failed CI/import must be visible, not silently skipped.
- GitLab support later must not change the domain contract for GitHub.

## Testing focus

- HMAC valid/invalid, stale timestamp, missing header, oversized payload.
- Duplicate delivery → one import/comment; replay returns original.
- Repo resolution: unknown repo, disabled connection, wrong org → no cross-tenant access.
- Push/PR → import starts with correct commit/root; merge → version link.
- PR comment: idempotent update, correct deltas, partial failure message, no secrets.
- Proposal PR: never targets main; body includes impact; no force-push; idempotent retry.
- Token handling: never logged/stored; expiry refresh.
- Sync attempt recorded on success/failure/quarantine.
- Webhook flood/rate limit behavior.

## Open questions / next steps

1. **GitHub App vs CI action:** product mentions both. Decide the primary flow; the action is
   simpler for MVP and avoids broad app permissions.
2. **Webhook secrets storage:** platform secret manager vs per-connection encrypted secret; no
   plaintext.
3. **Repo binding cardinality:** one per project (current product model) vs per architecture.
4. **PR comment ownership:** action posts vs backend posts. Backend posting needs a token with
   `pull_request:write`; action posting keeps it in customer CI.
5. **Merge→version timing:** is the version created when the change set is accepted, or only
   after merge? Product says merge creates a version linked to the commit; reconcile with the
   warehouse version flow.
6. **GitLab:** P2; keep provider port abstract.
7. **Monorepo roots:** multiple Terraform roots per repo; model as multiple `RepoBinding`s or a
   list of roots. Decide.
8. **Large artifacts:** upload to S3 with signed URLs rather than webhook body.

## Related

- [Modules index](../README.md) · [Terraform](../terraform/README.md) · [Warehouse](../warehouse/README.md) · [Sync](../sync/README.md)
- [PRD GI-1…GI-4](../../../../docs/product_context/06-prd-v3.md)
- [Sync lifecycle](../../../../docs/product_context/08-architecture-sync-contracts.md#6-sync-lifecycle)
- [Backend architecture](../../../docs/architecture.md)
