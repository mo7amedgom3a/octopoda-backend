# `terraform` module

> **Status: scaffold.** Registered as the `terraform` context. The importer, exporter,
> sanitizer and workflow files are docstring stubs; `templates/` is empty. This README is the
> design contract.

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers exist; see [Data ownership](#data-ownership). Repositories,
> services and routes are still stubs.

Owns the **Terraform/OpenTofu bridge**: import an existing repository/plan into warehouse
components and connections, and export a deterministic HCL module from a version. No AI in
code generation, no apply, no cloud credentials.

## Why it exists

Teams already have Terraform. The warehouse must be able to read it without becoming a
Terraform runner, and write it back as a reviewable PR without surprising diffs. This module
turns Terraform facts into change sets and graph snapshots into HCL:

```
repo / plan.json ──sanitize──▶ importer ──proposal──▶ warehouse
warehouse version ──exporter──▶ deterministic HCL ──artifacts/PR
```

Product references: [IM-1…IM-4](../../../../docs/product_context/06-prd-v3.md),
[08 component matrix](../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix),
[high-level §7](../../../../docs/product_context/high-level.md).

## Responsibilities

- Accept a Terraform/OpenTofu source or `plan.json` upload (manual or CI) and start an import
  job.
- **Sanitize** the payload before storage or any LLM call: redact secrets, sensitive variables,
  account IDs and state values.
- Parse the plan/source and map supported AWS resources to catalog kinds.
- Infer **containment** (VPC → subnet → resource) and **connections** from references, security
  group rules and IAM statements where reliable.
- Preserve every unknown resource as a `generic` component with source refs; never drop.
- Produce an **import report**: mapped count, coverage %, generic/unmapped list, warnings.
- Submit the result to `warehouse` as a **proposal** (never a direct apply).
- Export a version snapshot to **deterministic HCL**: stable ordering, provider/terraform
  blocks, variables/locals where needed, provenance comments, `moved` blocks for renames.
- Validate generated HCL (`fmt`, `init -backend=false`, `validate`) in CI/sandbox and fail the
  export with diagnostics if invalid.
- Run import/export as durable Temporal workflows; store artifacts and job status.
- Track source maps so round-trip sync can map component ↔ Terraform address/file/line.
- Be idempotent: same repo + commit + root + plan hash + tool version must not create duplicate
  jobs/changes.

## Boundaries (what it does not do)

- **Does not run `terraform apply` or mutate a cloud account.** No credentials, no apply.
- **Does not run plan/init/validate in the API process.** Those run in sandbox activities or the
  customer's CI; the API only ingests results.
- **Does not write the graph directly.** It submits a proposal through `warehouse`.
- **Does not own versions or state.** It reads a version snapshot for export; versions owns the
  snapshot.
- **Does not own Git operations.** PR creation/commenting belongs to `git_integration`; this
  module produces a patch/artifact.
- **Does not use an LLM for codegen.** Import heuristics and HCL templates are deterministic.
- **Does not access remote state backends or customer cloud APIs** in the MVP.
- **Does not own Sync Health**; it reports status to `sync`.
- **Does not parse CloudFormation/GitLab** in the MVP.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `ImportJob` | Durable import request | `job_…`; status queued/running/succeeded/failed; idempotency key; source metadata |
| `ExportJob` | Durable export request | version + format (`terraform`/`opentofu`); artifact ref |
| `SourceBundle` | Uploaded source/plan | Sanitized before persistence; hash; provenance |
| `SanitizationReport` | Redactions | Count + categories, never the secret values |
| `TerraformPlan` | Parsed plan model | Resource changes, addresses, provider config, module paths |
| `ResourceAddress` | `module.x.aws_lambda_function.y` | Stable logical address; source map |
| `SourceRef` | File/line/address | Multiple refs per component; used by provenance/UI |
| `MappedResource` | Canonical component draft | Kind, parent, overrides, companions, confidence |
| `UnmappedResource` | Unknown type | Preserved as `generic`; classification prompt |
| `ImportReport` | Result summary | Mapped/total, coverage, generic list, warnings, job id |
| `HclModule` | Generated files | Deterministic bytes per file; provenance comments |
| `MovedBlock` | Rename preservation | Emitted when a component handle/address changed |
| `ExportDiagnostics` | Validation errors | File/line/code/message; blocks success |

### Import pipeline

```mermaid
flowchart LR
    A[Upload / CI plan] --> B[Sanitize]
    B --> C[Parse plan/source]
    C --> D[Map kinds]
    D --> E[Infer parents]
    E --> F[Infer edges / IAM / SG]
    F --> G[Unknown → generic]
    G --> H[Build change-set ops]
    H --> I[warehouse proposal]
    I --> J[Import report + status]
```

Rules:

- Sanitization happens **before** persistence/LLM. Keep only the redacted payload unless the
  customer explicitly opts into encrypted raw storage.
- Parent inference is conservative: only when the reference is unambiguous; otherwise leave the
  component at the region/account root and flag it.
- Edge inference uses references, SG ingress/egress and IAM actions; ambiguous links are
  warnings, not silent guesses.
- Unknown resources become `generic` with source refs; the report lists them.
- The proposal contains the diff; a human accepts or rejects.

### Export pipeline

```mermaid
flowchart LR
    A[Version snapshot] --> B[Effective config]
    B --> C[Apply catalog templates]
    C --> D[Order resources + refs]
    D --> E[Emit HCL + provenance comments]
    E --> F[Add moved blocks]
    F --> G[Validate fmt/init/validate]
    G --> H[Store artifact + signed URL]
```

Rules:

- Deterministic: same snapshot + catalog version + templates → byte-identical HCL.
- Resource ordering follows a stable topological order (parents/references first), then address.
- Only non-default overrides are emitted; defaults stay in the catalog.
- Provenance comments identify the component/version and mark generated files.
- Renames produce `moved` blocks and preserve addresses/IDs.
- Validation must pass before the job is `succeeded`; failures include diagnostics and do not
  produce a “successful” artifact.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` (workflows not registered yet) | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Import/export request/response | stub |
| `application/services.py` | Start/status import/export | stub |
| `application/importer.py` | plan/source → mapped graph ops | stub |
| `application/exporter.py` | graph → HCL | stub |
| `application/sanitizer.py` | redaction | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | jobs, source refs, reports | implemented |
| `domain/value_objects.py` | address, hash, formats | implemented |
| `ports/inbound.py` | Import/export facade | stub |
| `ports/outbound.py` | Warehouse/catalog/versions/storage/sync | stub |
| `infrastructure/` | Job persistence, artifact store | stub |
| `workflows/` | Import/export workflows + activities | stub |
| `templates/` | HCL templates (empty) | stub; see [README](templates/README.md) |
| `adapters/` | Catalog/warehouse/versions/sync adapters | empty |

## Public contract (target)

```python
class TerraformFacade(Protocol):
    async def start_import(self, cmd: StartImport) -> ImportJobDTO: ...
    async def get_import(self, job_id: str) -> ImportJobDTO: ...
    async def start_export(self, cmd: StartExport) -> ExportJobDTO: ...
    async def get_export(self, job_id: str) -> ExportJobDTO: ...
```

Outbound ports:

- `WarehouseProposalPort` — submit a proposal with ops/diff.
- `CatalogPort` — kind mapping, defaults, parent/connection rules.
- `VersionsPort` — read a version snapshot for export.
- `ProjectsPort` — scope/repo metadata.
- `ArtifactStorePort` — write import reports/export zips; signed URLs.
- `SyncPort` — record adapter attempt/health.

## Use cases and business rules

1. **Start import** — requires project scope and a source (upload or CI reference). Reject
   duplicate `(repo, commit, root, plan_hash)` idempotently. Sanitize, persist job, start
   workflow.
2. **Import plan** — parse resources/modules/variables; map the 8 MVP kinds; infer parents and
   edges; unknown → generic; produce ops + report.
3. **Propose** — submit to warehouse with origin `import`, author `ci`/`user`, base revision
   (head) and an idempotency key. Never auto-apply.
4. **Report** — status, counts, coverage, unmapped list, warnings, and the resulting
   proposal/version IDs. Expose in the UI and PR comment.
5. **Start export** — for a version/format; idempotent by version+format+catalog version.
6. **Export** — load snapshot, compute effective configs, render templates, add moved blocks,
   validate, store zip/artifacts. Return signed URLs.
7. **Status/logs** — durable job status; log lines paged/cursored; no secrets.
8. **Source mapping** — persist component ↔ Terraform address/file/line; used by provenance and
   future round-trip sync.
9. **Sanitize** — redact secret values, sensitive variables, account IDs; report counts only.
10. **Validate** — run `fmt`/`init -backend=false`/`validate` in the sandbox; if unavailable in
    CI, the export is marked unvalidated (not silently successful).

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/orgs/{orgId}/projects/{projectId}/imports` | Start import (upload or CI) |
| `GET` | `/v1/imports/{importId}` | Status + report + unmapped |
| `GET` | `/v1/imports/{importId}/logs?cursor=` | Job logs |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/versions/{v}/exports` | Start export |
| `GET` | `/v1/exports/{exportId}` | Status + signed artifact URL |

The exact paths are in [API/data structures](../../../../docs/product_context/api-data-structure.md).
Long jobs return `202` + a job resource; progress over WebSocket (`job.progress`).

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `job.progress` | Import/export step changes | UI, sync, git comment |
| `import.completed` | Import proposal ready | UI, `git_integration`, `sync` |
| `import.failed` | Job failed/quarantined | UI, `sync`, audit |
| `export.completed` | Artifact ready | UI, `git_integration` |

Temporal workflows:

- **`ImportWorkflow`** — sanitize → parse → map → infer → propose → report. Activities:
  fetch/read source, sanitize, parse plan, map resources, infer edges, submit proposal, write
  report.
- **`ExportWorkflow`** — load snapshot → render → validate → store artifact. Activities: read
  snapshot, render HCL, validate, upload zip.

Workflow ID = job ID; activities idempotent; partial failure keeps the job visible.

## Data ownership

Implemented in Postgres schema **`terraform`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#terraform).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `terraform.export_jobs` | `ExportJob` | `ExportJobRow` (PK `id`) | — |
| `terraform.file_ownership` | `FileOwnership` | `FileOwnershipRow` (PK `id`) | `(architecture_id, path)` |
| `terraform.import_jobs` | `ImportJob` | `ImportJobRow` (PK `id`) | `(org_id, idempotency_key)` |

## Dependencies and collaboration

- **Consumes:** `catalog` (mapping/rules/templates metadata), `projects` (scope/repo),
  `warehouse` (submit proposal), `versions` (export snapshot), `sync` (health), object storage,
  sandbox/worker.
- **Exposed to:** `git_integration` (trigger imports/PR artifacts), `evidence` (HCL for scans),
  API/UI, maybe `agents`/`mcp` (start import/export? likely not in MVP).
- **Never:** writes graph directly, touches cloud credentials, pushes to Git, owns versions.
- **Flow:** `git_integration` → `TerraformFacade.start_import` → workflow → `WarehouseFacade` →
  proposal → `git_integration` comment.

## Invariants and security

- No cloud credentials; no apply/plan against a customer account in this service.
- Sanitize before persistence/LLM; only redaction counts escape; raw secrets never stored by
  default.
- Unknown resources are never dropped; generic + source refs + report.
- Import is always a proposal; no direct apply.
- Deterministic export; no AI; validate before success.
- Renames preserve stable IDs/addresses and emit `moved`.
- Idempotency by repo/commit/root/plan hash and job key.
- Tenant scope on every job/artifact; signed URLs are short-lived.
- Path traversal protection for repo roots and artifact names.
- Generated HCL must not embed secrets; variables may reference secret managers instead.

## Testing focus

- **Golden repos:** 10 → 25 pinned AWS Terraform repos; expected component/edge counts and
  known unknowns; import is reproducible.
- Mapping: every supported type; unknown → generic; reference-based parents; SG/IAM edges.
- Sanitizer: real-like plan with secrets/account IDs; no secret in persisted payload/logs.
- Idempotency: same source/job key → one job/proposal; replay is safe.
- Proposal: import never auto-applies; diff correct.
- Export determinism: repeated exports byte-identical; snapshot tests.
- HCL validates: `fmt`, `init -backend=false`, `validate` in CI.
- Rename → `moved` block; stable IDs.
- Partial/unknown import: report coverage; no data loss.
- Tenant isolation for jobs/artifacts; signed URL expiry.

## Open questions / next steps

1. **Importer input:** `plan.json` only vs HCL source parsing. Plan is more reliable for values;
   source is better for file/line/source refs. MVP likely plan + optional source map.
2. **Terraform vs OpenTofu:** generated HCL must work with both; validation uses pinned
   OpenTofu. Decide supported versions.
3. **Sandbox runtime** (D11): where `init/validate/plan` runs; no cloud creds, egress limited.
4. **State handling:** no remote state in MVP; `plan.json` supplies values. Confirm.
5. **Mapping confidence:** when parent/edge inference is ambiguous, leave at root + warning vs
   best guess. Prefer explicit warnings.
6. **Export granularity:** one module per architecture vs provider/resource files. Product
   examples use modules; decide and template accordingly.
7. **`moved` blocks:** require a source map/history of handles; define rename detection rules.
8. **Import report storage:** table vs artifact JSON; both may be needed for query/UI.
9. **CloudFormation** is post-MVP; do not leak CFN assumptions into the domain.

## Related

- [Templates](templates/README.md)
- [Modules index](../README.md) · [Catalog](../catalog/README.md) · [Warehouse](../warehouse/README.md) · [Versions](../versions/README.md)
- [PRD import/export](../../../../docs/product_context/06-prd-v3.md)
- [Sync contracts §9](../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix)
- [Backend architecture](../../../docs/architecture.md)
