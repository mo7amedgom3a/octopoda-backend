# `git_integration` — build plan

**Status:** phase 2 delivered (5 Dec 2026) · **Contract:** [README.md](README.md) · **Operator
guide:** [docs/git/github-app.md](../../../../docs/git/github-app.md)

| Phase | Scope | State |
| --- | --- | --- |
| **1 — Mocked repo sync** | Mock repo source → sandbox (credential-free `terraform plan` **and** scanners on the repo HCL in one pass) → import proposal + evidence → PR-comment preview | **delivered** |
| **2 — GitHub App** | App install + repository scope, signed webhooks (push / pull_request / installation), tarball fetch, post/update the PR comment, repository analyst (A9) with a fix PR, PR monitoring | **delivered** |
| 3 — Proposal → PR, merge → version | GI-3/GI-4 remainder: a human-authored proposal becomes a PR (the fix-PR writer is reusable); auto-apply on merge stays out of scope | later |

## Phase 1 — mocked repo sync

```
POST /v1/architectures/{a}/git/repository   bind {provider: "mock", fullName, branch, rootPath}
POST /v1/architectures/{a}/git/syncs        "pull now" (Idempotency-Key) → 202 {syncId}
        │
        ▼  RepoSyncJob (in-process)
  1. RepoSource.fetch(fullName, ref)          mock: octopoda-examples/<dir> → examples/<dir> → files + commit sha
  2. SourceScanPort.scan(files, include_plan=True)   (evidence)
        one sandbox pass: fmt · terraform init/plan/show (mock-credential provider override)
                          · checkov · trivy · tflint · opa
        → findings stored as evidence (run trigger "repo-sync", no version) + plan.json returned
  3. PlanImportPort.import_plan(plan.json, source=ci, sha, branch, root) → proposal   (terraform)
  4. ci_syncs row (report: coverage, proposal, findings summary, cost delta) · sync attempt · audit
GET  /v1/orgs/{org}/git/syncs/{id}            status + report
GET  /v1/orgs/{org}/git/syncs/{id}/comment    markdown (M-GIT-01, per sync)
GET  /v1/architectures/{a}/pr-comment?from=&to=   markdown + report between two versions
```

| # | Decision | Why |
| --- | --- | --- |
| P1 | `RepoSource` outbound port; `MockRepoSource` serves `octopoda-examples/<dir>` from `examples/<dir>` (commit sha = SHA-1 of the pulled tree). The GitHub App source implements the same port in phase 2 | The UI and the loop are real now; only the fetch is mocked |
| P2 | Only `*.tf`, `*.tfvars`, `.terraform.lock.hcl` are pulled (≤ 500 files, ≤ 5 MB); paths are safe-joined under `rootPath` | Scanners and plan need nothing else; bounded input |
| P3 | The plan runs in the **same sandbox pass** as the scanners (evidence owns the sandbox): `init -backend=false [-plugin-dir]`, `plan -refresh=false -lock=false -input=false`, `show -json`; an injected `zz_octopoda_override.tf` gives the AWS provider mock credentials + `skip_*` flags | Credential-free (fake static keys, never real ones; `AWS_*` env stays forbidden). One pass, as decided |
| P4 | Repo-scan findings are stored as normal evidence with `version_id = null`, target = architecture, run trigger `repo-sync`; addresses map to components through the head graph's import `sourceRefs` when they exist | The evidence pipeline becomes version-optional in four places instead of gaining a parallel store |
| P5 | The import goes through `PlanImportPort.import_plan` (source `ci`, commit, branch, root): same sanitizer, mapper and proposal as uploads | One importer |
| P6 | A failed plan (no plan.json) still stores scanner findings; the sync fails with the plan diagnostics. A failed scan never blocks the import | Partial results stay visible |
| P7 | The sync job record is `git.ci_syncs` (`report.status` = queued/running/succeeded/failed + steps); one `github`-adapter attempt per sync (component id kept, display name "Git repository", enabled) | No new table |
| P8 | Migration `0008`: `git.repositories.architecture_id` (nullable, no FK) | The import needs a target |

## Phase 2 — GitHub App (designed)

App JWT (RS256) → installation token cached in memory · `POST /v1/adapters/github/events` (HMAC
`X-Hub-Signature-256`, ≤ 1 MB, dedupe `X-GitHub-Delivery`, unknown repo → 202 ignored) ·
`workflow_run.completed` → fetch → the same `RepoSyncJob` · post/edit one PR comment
(`pr_comments`, skip unchanged hash) · settings `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`,
`GITHUB_WEBHOOK_SECRET`, `GITHUB_API_URL` · tests on `httpx.MockTransport`.

## Phase 1 — as delivered

- **Verified for real:** the local sandbox plans `examples/orders-infra` credential-free in ~3 s (25
  resource changes); `tests/unit/test_git_repo_sync.py::test_local_plan_*` runs whenever Terraform +
  `~/.terraform.d/plugin-cache` exist. Set `TERRAFORM_PLUGIN_DIR` to plan offline.
- Also fixed on the way: proposal cost impact priced an empty head graph and failed ("at least one
  service is required") — the first import into a fresh architecture now prices as $0 → total.
- Scanners need Checkov/Trivy/TFLint on the host for the local sandbox (or the execution engine);
  a missing optional tool is a warning, a missing Checkov fails the scan step but not the import.
- **Version-range form delivered:** `GET /v1/architectures/{a}/pr-comment?from=&to=` on top of the
  new evidence findings delta (`FindingsDeltaPort`, by fingerprint). Verdict: a new critical finding
  fails; a new high finding or an unscanned version warns. Renames show as remove + add (the diff
  is by handle, like the sync report).


## Phase 2 — as delivered

| # | Decision | Why |
| --- | --- | --- |
| P9 | **GitHub App, installation tokens only.** App JWT (RS256) → installation token cached until 5 min before expiry, in memory, never persisted. No user tokens, no OAuth. | The App can read code and write PRs by itself; nothing per-user to store or leak |
| P10 | **The install round trip is a signed HS256 state** (10 min, `jti` consumed once in `core.idempotency_keys`). The setup URL is public; the state names the org/project/architecture. | No session on a browser redirect, no replay, no guessed installation ids |
| P11 | **One workspace owns an installation** (unique `(provider, external_id)`; a second org gets 409). The repository scope is what the person picked during install. | An installation id alone must not let another tenant read someone else's repositories |
| P12 | **Scope on the binding:** `rootPath` (plan cwd), `rootPaths` (watched folders, glob-free prefixes), `branches` (fnmatch globs). A push syncs when the branch matches **and** a changed path is inside a watched folder. | "Custom branches and specific folders" without a second table |
| P13 | **Webhooks: verify → dedupe → dispatch inline.** HMAC-SHA256 (`compare_digest`), 2 MB cap, unique `(provider, delivery_id)`, per-installation fixed window (Redis with a local fallback). Unknown repo, unmatched branch/folder or an unsupported event is `ignored` and still 202. A delivery whose processing failed may be retried by GitHub (same row is reused). | GitHub retries; the sync itself is the background work, so the handler stays fast |
| P14 | **A PR comment per pull request, content-hash idempotent.** `git.pr_comments` is unique on `(repository_id, pr_number)`; an unchanged report makes no API call, a changed one PATCHes the same comment. | Re-runs and retries must not spam the PR |
| P15 | **The fix PR is one commit on `octopoda/repo-fix-<sync>-<sha7>`** via the Git Data API (blob → tree → commit → ref → PR), reusing an existing open PR for the branch. The default branch is never a target ref. | Reviewable, reversible, and Octopoda never writes `main` |
| P16 | **A9 is a bounded two-persona loop** (analyst → fixer, ≤2 rounds, ≤12 model turns each) over an evidence-owned sandbox session. Writes are limited to Terraform inputs under the watched folders; `tofu init -get=false`; the plan is credential-free. | Fix what blocks *the plan*, never invent resources; a bad repository cannot reach the network or the host |
| P17 | **The sandbox session is step-wise:** local keeps one temp dir; remote re-materializes the file map per command with `image_key=workbench`. Bounded (≤200 files/5 MB), 30 min TTL, 16 KB back to the model. | No long-lived sandbox to secure; no execution-engine changes for the MVP |
| P18 | **The analyst never decides the import:** the sync re-scans the corrected files with the normal pipeline (scanners + plan). The analyst's plan is a signal, not the imported document. | One authoritative scan/plan path, already tested |
| P19 | **Merge → version is honest:** a merged PR updates `git.pull_requests` (head, merge sha, state) and syncs the base branch. The version link is set when the resulting proposal is applied, or the head version when the import shows no changes. | No auto-apply: the warehouse still needs a person |
| P20 | **Migration `0015`**: `git.installations` (new), `repositories.installation_id/root_paths/branches` (backfilled from the phase-1 binding), `pull_requests.ci_sync_id/base_branch`, unique `(repository_id, number)` and `pr_comments (repository_id, pr_number)`. | Phase-1 bindings keep behaving exactly as before |

Known limits: the analyst runs in-process with the sync (no Temporal durability); a worker restart
loses a session (the sync fails visibly and retries from scratch); `rg` is preferred but the sandbox
falls back to `grep` until the workbench image ships ripgrep; remote sessions pay one sandbox
provision per command.


## Phase 3 — two-way sync and onboarding (8 Dec 2026, in progress)

Approved plan: repository onboarding agents plus bidirectional git ↔ platform sync. The decisions:

- The platform writes only the managed folder `<root>/octopoda/`.
- Every applied version updates one rolling PR (it can be switched off per binding).
- A merge is applied automatically when it is clean, and becomes a conflict proposal otherwise.
- Other IaC is detected and used as design input; only Terraform is imported one-to-one.

| Step | State |
| --- | --- |
| G1 inventory, and the agents read the bound repo through the App | done |
| G3 reconcile import plus export baseline (real-Terraform round-trip test over the reference architectures) | done |
| G4 migration `0018`: binding settings, cursor, ledger, onboardings; `versions.source_commit` | done |
| G5 export runner, sweeper, Push now, sync state and settings API, managed-folder pass in the sync | done |
| G6 auto-apply on merge (guardrails, overlap since the last export or applied commit, system actor via `ImportAcceptPort`) | done |
| G2 onboarding: snapshot → inventory → import or agent design → assess (security, cost, advisor, reviewer) | done |
| G7 frontend: onboarding panel, sync state card, commit chips, conflict banner, sync-health page | done (e2e spec written; a full run needs a sandbox whose provider mirror has `aws 6.36.0`) |

Known limits of G2:
- The onboarding advances a `waiting` design only on a read (`GET`). There is no sweeper.
- In-process tasks are lost on a restart. A `running` onboarding that has not moved for 45 minutes no longer blocks a new one, but it keeps its `running` status.
- On the design path, a durable (Temporal) run needs the rebuilt images.
