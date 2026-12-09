# `git_integration` module

> **Status: phase 2 implemented (5 Dec 2026) — GitHub App, scoped sync, PR comment, repository
> analyst. Phase 3 (two-way sync) in progress (8 Dec 2026): reconcile import, ledger, export.** Plan and decisions: [PLAN.md](PLAN.md). Operator guide:
> [docs/git/github-app.md](../../../../docs/git/github-app.md).

### What is live

| Piece | Where |
| --- | --- |
| **GitHub App**: install URL with a signed single-use state, setup callback, installations and the repository picker (`GET /v1/orgs/{org}/git/installations`, `…/{id}/repositories`), App JWT → cached installation tokens | `application/services.py`, `application/install_state.py`, `infrastructure/github/client.py` |
| **Signed webhooks**: `POST /v1/adapters/github/events` (HMAC-SHA256, delivery-id dedupe, size cap, per-installation limit) dispatching `push`, `pull_request`, `installation`, `installation_repositories` | `api/router.py`, `application/webhooks.py`, `domain/webhooks.py` |
| Repository scope: `rootPath` (the Terraform root), `rootPaths` (watched folders), `branches` (globs); one binding per architecture; migration `0015` | `domain/entities.py`, `application/policy.py` |
| Sync: `POST /v1/architectures/{a}/git/syncs` (Idempotency-Key, 202), `GET …/git/syncs`, `GET /v1/orgs/{org}/git/syncs/{id}` | `application/runner.py` — fetch → **A9 analyst** → **one sandbox pass** (scanners + credential-free plan) → `PlanImportPort.import_plan` (proposal) → diff + cost → fix PR → PR comment → `ci_syncs.report` |
| **PR comment**: posted/updated in place per pull request (content-hash idempotent) through the App; the markdown preview is `GET /v1/orgs/{org}/git/syncs/{id}/comment` | `application/publisher.py`, `domain/report.py` |
| **Fix PR**: corrections the analyst made become one commit on `octopoda/repo-fix-…` and a PR against the default branch; never pushes the base branch | `infrastructure/github/client.py` (`commit_files`, `open_pull_request`), `application/publisher.py` |
| **PR monitoring**: `pull_request` events keep `git.pull_requests` in step (head, merged, closed, merge commit) and re-sync the head; merged PRs sync the base branch; `GET /v1/orgs/{org}/git/pull-requests` | `application/webhooks.py`, `api/router.py` |
| Repository source: `octopoda-examples/<dir>` fixtures (mock) or the App's tarball (bounded extraction: no links, no traversal) | `infrastructure/mock_source.py`, `infrastructure/github/source.py` |
| PR comment for a version range: `GET /v1/architectures/{a}/pr-comment?from=&to=` | `application/range_comment.py` |
| Sync Health `github` adapter ("Git repository"), audit `git.*`, events `git.sync.completed/failed` | |

### Phase 3: two-way sync (8 Dec 2026, in progress)

| Piece | Where |
| --- | --- |
| **Infra inventory** of a repository (Terraform/OpenTofu, CloudFormation, SAM, CDK, Pulumi, Serverless, k8s, Helm, compose, Dockerfile, CI) plus the app profile; a repo with no Terraform syncs as `import: skipped(no-terraform)` | `app/shared/repo_inventory.py`, `application/runner.py` |
| **Agents read the bound repo through the App** (`RepoSnapshotPort`), not public HTTP | `application/snapshots.py`, `agents/adapters/bound_repository_adapter.py` |
| **Reconcile import** (add/update/remove/edges; matched by `octopoda:component` tag → export address → sourceRef → kind+handle; removals scoped to the root) with an **export baseline** (three-way merge) | `terraform/application/reconcile.py` |
| Two plan roots per sync: the hand-written root (read-only input, no merge base) and the **managed folder** `<root>/octopoda/` (merge base: `export_baseline`) | `application/runner.py` (`split_managed`) |
| **Ledger and cursor** (migration `0018`): binding settings (`managed_path`, `auto_push`, `auto_apply`, `sync_branch`), `last_imported_sha`, `last_exported_*`, `export_baseline`/`pending_baseline`, `git.sync_links`, `git.onboardings`, `versions.source_commit` | `domain/entities.py`, `infrastructure/` |
| **Export** (platform → git): render (module layout, approved spec) → credential-free plan (a failing plan blocks the push) → one commit on the sync branch, folder replaced exactly → rolling PR. A sweeper (`GIT_EXPORT_ENABLED`, off by default) or `POST /v1/architectures/{a}/git/exports` ("Push now", 202). | `application/export.py` |
| State and settings: `GET /v1/architectures/{a}/git/state` (`in_sync`, `platform_ahead`, `git_ahead`, `diverged`, `unlinked`), `PATCH /v1/architectures/{a}/git/repository` (admin) | `application/sync_state.py`, `application/services.py` |

The two-way sync rests on four invariants:

- The export writes only under the managed folder (path guard). It never touches the default branch and never force-pushes: an open sync PR is fast-forwarded, otherwise a fresh `…/v<seq>` branch is cut.
- An open sync PR's baseline is `pending_baseline`. It becomes the merge base only when the PR merges (webhook). Reconciling `main` against an unmerged export would read the platform's new components as "removed in git".
- A version that came from git (`source_commit`) is never pushed back.
- Our own sync PR is not synced: its content is the platform's render, already planned before the push.

**Auto-apply (G6).** After a sync of the watched default branch, each root's import proposal is
accepted as the system (`git-auto-apply`), through the warehouse's `ImportAcceptPort`. That port
takes only an open `terraform-import` proposal, and only from a system actor. The version gets
`source_commit` and an `in` ledger link, so it is never pushed back.

A change is **held** for a person when:

- auto-apply is off for the binding;
- it is not the default branch;
- it is the binding's first import;
- the sync found a critical finding;
- it removes more than `GIT_AUTO_APPLY_MAX_REMOVALS` (10) components or makes more than `GIT_AUTO_APPLY_MAX_OPS` (150) changes.

It is a **conflict** (state `diverged`, event `git.sync.conflict`, never merged) when it touches a
path the platform changed after the newest revision git is known to hold (the last export or the
last applied commit). The PR comment says which of these happened.

The export renders only what the managed folder owns. Components imported from another root are
that code's, so they are left out. A version made only of those counts as exported, with nothing
pushed.

**Onboarding (G2).** `POST /v1/architectures/{a}/git/onboarding` (engineer+, Idempotency-Key,
202) and `GET …/git/onboarding` (the latest) take a newly bound repository from "connected" to
"a proposal with an assessment". The runner is `application/onboarding.py`, in process. It
records each step in `report.steps` and emits `git.onboarding.updated`.

1. **Snapshot and detect.** The App tarball gives the inventory.
2. **Import or design.**
   - If the bound root has Terraform, the first sync runs. Its reconcile import is the proposal.
     It is held, because a first import is never auto-applied.
   - Otherwise a `planner` run designs from the bound repository. It gets `context.onboarding`,
     reads the repository through the App, and uses other IaC as design input. A run that stops at
     the requirement choices leaves the onboarding `waiting`. Answering them in the agent panel
     resumes the same run, and the next `GET` carries the onboarding on.
3. **Assess.** An `assess` run (A6+) scans the head and the proposal in the sandbox, then points
   the security, cost and reliability specialists at the proposal's graph. It returns `assessment`:
   - `security`: findings by severity, introduced, blocking, fixes
   - `cost`: current, proposed and delta, plus levers
   - `reliability`
   - `review`: a verdict of `ok`, `attention` or `blocked`

   A failed assessment is reported in `assessment.skipped`. It does not fail the onboarding.
4. **Report.** `otherIac` lists the non-Terraform stacks found and how each was used.

The agent runs act as the person who started the onboarding: their role and scopes, snapshotted
in `created_by`. Nothing is applied: a person accepts the proposal. One onboarding runs per
architecture at a time; a second `POST` while one is in flight returns it.

The studio (G7, `octopoda-front/src/features/git`) shows:
- the onboarding as steps, with the infrastructure found and the assessment;
- the two-way state, the rolling sync PR, the auto-push and auto-apply toggles, and "Push now";
- a git-conflict notice on the proposal a merge conflicted on;
- commit chips on versions;
- a Sync health page with the git timeline.

A held auto-apply names the proposals that wait for review (`autoApply.pending`).

A failed plan still stores the scanner findings; cost/diff/comment/pull-request failures are report
notes, not failures. Repo-scan findings are evidence with `version_id = null` (run trigger
`repo-sync`). The analyst is optional (`AGENTS_REPO_ANALYST`) and skipped without a model.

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
- **Does not store webhook secrets in plaintext** in the database/UI; the App secret and private
  key live in the deployment environment.
- **Does not let the analyst escape the checkout.** Commands are argv (no shell) from an allowlist;
  writes are limited to `.tf`/`.tfvars`/`.hcl` inside the watched folders; no network, no cloud
  credentials, bounded outputs; repository text is data, never instructions.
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
| `module.py` | `ModuleSpec` (webhook dispatch is in-process today) | wired |
| `api/router.py` | Bind, syncs, comment, installations, picker, webhook, pull requests | implemented |
| `api/schemas.py` | Public request/response shapes (camelCase) | implemented |
| `application/services.py` | Installation, binding, sync, comment, PR list | implemented |
| `application/webhooks.py` | Verify/dedupe/dispatch, PR tracking | implemented |
| `application/runner.py` | The sync job: fetch → analyst → scan/plan → import → impact → fix PR → comment | implemented |
| `application/publisher.py` | PR comment (idempotent) and fix PR | implemented |
| `application/install_state.py` | Signed, single-use install state | implemented |
| `application/policy.py` | Roles, root/branch normalization | implemented |
| `domain/entities.py` | Installation, repository, delivery, sync, pull request, comment | implemented |
| `domain/webhooks.py` | Signature, event parsing, touched paths | implemented |
| `domain/report.py` | Comment/PR body renderers, verdicts, diffs | implemented |
| `domain/repositories.py` | `GitStore` protocol | implemented |
| `ports/outbound.py` | Repo source, GitHub read/write, analyst, scanner, importer, graph/cost reader, publisher | implemented |
| `infrastructure/github/` | App client (JWT, tokens, comments, commits, PRs), tarball source | implemented |
| `infrastructure/repositories.py` | SQL store | implemented |
| `adapters/` | evidence, terraform, warehouse, versions, agents (analyst), rate limit | implemented |
| `workflows/` | Temporal workflows (not used: the sync runs in-process) | stub |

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

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/v1/adapters/github/events` | HMAC only | GitHub webhook: 202 accepted/ignored/duplicate, 401 bad signature, 404 not configured, 413, 429 |
| `GET` | `/v1/git/setup` | signed state | App setup callback → 302 back to the studio |
| `POST` | `/v1/architectures/{a}/git/connect-url` | admin | App install URL with a signed single-use state |
| `GET` | `/v1/orgs/{org}/git/installations` | admin | the org's installations and how many repositories are bound |
| `GET` | `/v1/orgs/{org}/git/installations/{id}/repositories` | admin | the picker (server-minted installation token) |
| `POST/GET/DELETE` | `/v1/architectures/{a}/git/repository` | admin / read | bind (provider, installation, fullName, rootPath, rootPaths, branches), read, unbind |
| `GET` | `/v1/git/sources` | read | providers that can be bound (GitHub lists per installation) |
| `POST` | `/v1/architectures/{a}/git/syncs` | engineer+ | pull now (`Idempotency-Key`, 202) |
| `GET` | `/v1/architectures/{a}/git/syncs` | read | sync history (cursor) |
| `GET` | `/v1/orgs/{org}/git/syncs/{id}` | read | one sync: steps, plan, import, findings, cost, agent, fix PR |
| `GET` | `/v1/orgs/{org}/git/syncs/{id}/comment` | read | the markdown the App posts |
| `GET` | `/v1/architectures/{a}/pr-comment?from=&to=` | read | comment between two versions |
| `GET` | `/v1/orgs/{org}/git/pull-requests` | read | PRs Octopoda opened/tracked, with state and version link |

The webhook path is public but signature-verified, deduplicated, rate-limited and size-limited.
No secret is ever put in a query string.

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

1. ~~**GitHub App vs CI action:**~~ **answered** — the App is the primary flow (phase 2); a CI
   action could post to the same endpoints later.
2. ~~**Webhook secrets storage:**~~ **answered** — one App-level secret in the deployment env; no
   per-tenant secret is stored.
3. ~~**Repo binding cardinality:**~~ **answered** — one binding per architecture (migration `0008`),
   one root per binding with extra watched folders.
4. ~~**PR comment ownership:**~~ **answered** — the backend posts through the App.
5. **Merge→version timing:** the merge triggers a sync of the base branch; the version link is set
   when the resulting proposal is applied (or the head version when the import shows no changes).
   Auto-apply on merge is deliberately not implemented.
6. **GitLab:** P2; the provider port stays abstract.
7. ~~**Monorepo roots:**~~ **answered** — `rootPath` + `rootPaths` on one binding.
8. **Large artifacts:** still using bounded tarballs (40 MB cap); an S3 hand-off is a later step.
9. **Persistent analyst sessions:** the sandbox is re-materialized per command on hosted backends;
   a long-lived session is a later optimisation (see PLAN).

## Related

- [Modules index](../README.md) · [Terraform](../terraform/README.md) · [Warehouse](../warehouse/README.md) · [Sync](../sync/README.md)
- [PRD GI-1…GI-4](../../../../docs/product_context/06-prd-v3.md)
- [Sync lifecycle](../../../../docs/product_context/08-architecture-sync-contracts.md#6-sync-lifecycle)
- [Backend architecture](../../../docs/architecture.md)
