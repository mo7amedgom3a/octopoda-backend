# `git_integration` — build plan

**Status:** phase 1 delivered (1 Dec 2026) · **Contract:** [README.md](README.md)

| Phase | Scope | State |
| --- | --- | --- |
| **1 — Mocked repo sync** | Mock repo source → sandbox (credential-free `terraform plan` **and** scanners on the repo HCL in one pass) → import proposal + evidence → PR-comment preview | **delivered** |
| 2 — GitHub App | Real source: App JWT → installation token, signed `workflow_run` webhooks, artifact or tarball fetch, post/update the PR comment | designed (below) |
| 3 — Proposal → PR, merge → version | GI-3/GI-4 | later |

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

