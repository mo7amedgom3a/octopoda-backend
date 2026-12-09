# `terraform` module

> **Status: implemented (29 Nov 2026).** Import (P4), HCL rendering (Phase B) and export jobs
> (Phase C) are live: 6 routes, 67 tests, no migration. See [PLAN.md](PLAN.md) for the decisions and
> the delivery evidence.

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers; see [Data ownership](#data-ownership).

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

Layout (`application/layout.py`, default `modules`; `?layout=flat` keeps one file per type):

```
main.tf  providers.tf  variables.tf  outputs.tf  versions.tf  moved.tf  [locals.tf]
modules/<domain>/{main.tf, variables.tf, outputs.tf, versions.tf}
[env/<name>.tfvars  tests/<name>.tftest.hcl  README.md]      (from a generation spec)
```

- The domain comes from the kind (`domain_of`): network, security, data, messaging, compute, ai,
  edge, observability, else core. Empty domains are not emitted.
- A reference that crosses a module (`aws_x.n.attr`) becomes `var.x_n_attr` in the consumer, an
  `output` in the owner and a wiring line in root `main.tf`. A cross-module `depends_on` is lifted
  to the module call unless it would make the module graph cyclic (`OCTO_TF_400_MODULE_CYCLE`).
- `HclModuleDTO.addresses` are module-qualified (`module.compute.aws_lambda_function.api`);
  evidence's `SourceMap` also accepts the bare form a scanner reports for a module folder.
- `moved` blocks live in the root and use module-qualified addresses.

### Generation spec (plan → approve → generate)

How the graph is parameterised and packaged is decided by a **`TerraformGenerationSpec`**
(`domain/generation_spec.py`), written by the IaC agent (skill `platform/octo-to-terraform`) or a
person, and approved before it shapes the Terraform people see and export. The spec never contains
resource HCL: every resource is still rendered from the graph.

| Spec field | What the exporter does with it |
| --- | --- |
| `versions` | `required_version` / `aws` constraints in every `versions.tf` (default `~> 1.9`, `~> 6.36`) |
| `backend` | `backend "s3"` in the **root** `versions.tf` only |
| `locals.common_tags` | `locals.tf` + `default_tags { tags = local.common_tags }` in `providers.tf` |
| `variables[].binds` | the bound literal becomes `var.<name>`; typed, described, validated root variable; passed through to the module that reads it (no default or validation there) |
| `outputs` | module output + described root output (`module.<domain>.<kind>_<handle>_<attr>`) |
| `module_overrides` | moves a component (by handle) into another domain module |
| `environments` | `env/<name>.tfvars` (keys: declared variables or `region`) |
| `tests` | `tests/<name>.tftest.hcl`, verbatim (must be fmt-canonical) |
| `readme` | `README.md` |

- `exporter.render(..., spec=)` / `render_draft(..., spec=)`; no spec and `{}` render the same bytes.
  A binding or output that names an unknown handle is a `OCTO_TF_400_SPEC_BINDING` diagnostic.
- `application/spec_check.py` checks a spec against the graph and catalog before it is approved:
  the bound attribute exists in the kind's schema, is not a nested block, is not wired by the
  exporter (parent, companion, security group, edge, redacted secret, `tags`), and has the
  variable's type; defaults and tfvars fit their type; outputs and overrides name real
  components. Errors block approval; warnings (an output attribute outside the schema) are shown.
- `TerraformPlan` (`terraform.plans`, migration `0017`) stores a spec per architecture with the
  graph revision it was written against: `draft → approved → superseded`. *Stale* is computed
  (the head's revision is past `base_revision`), so an approved plan stays in force until a new
  one is approved. Public id prefix `tfp_`.
- **The approved spec shapes every render:** the live view, a version's preview and exports
  (`ExportRunner` looks it up per job; the export carries an `OCTO_TF_200_PLAN` info diagnostic
  naming the plan). The previews return `reviewed`, `planId` and `planStale`; without an approved
  plan a render is an unreviewed preview (`reviewed: false`) of the plain exporter output.
- Drafts come from the A10 Terraform planner (an agent run with `agent: "terraform"`, see the
  agents README) or a person's edit; only a person approves.

**Baseline changes (5 Dec 2026, change `bundle_hash` once for every architecture):**
`required_version = "~> 1.9"` (was `>= 1.6`); every variable and output, root and module, is typed
and described (tflint `terraform_typed_variables`, `terraform_documented_variables`/`_outputs`);
an owner no longer `depends_on` a companion that is also its child (a VPC and its internet
gateway, a load balancer and its listener): that was a cycle `terraform plan` rejected.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec`: router + both workflows/activities | wired |
| `api/router.py` | 6 routes (imports, logs, exports, artifact) | implemented |
| `api/schemas.py` | request/response models (OpenAPI) | implemented |
| `application/services.py` | `ImportService`, `ExportService` (create/read/logs/enqueue) | implemented |
| `application/runner.py` | `run_import`: sanitize → map → propose | implemented |
| `application/export_runner.py` | `run_export`: render → validate → zip → store | implemented |
| `application/importer.py` | plan.json → components/edges (pure) | implemented |
| `application/sanitizer.py` | sensitive flags + key names + ARN account ids (pure) | implemented |
| `application/hcl.py` | deterministic HCL writer (pure) | implemented |
| `application/exporter.py` | version snapshot → HCL module (pure) | implemented |
| `application/validation.py` | `terraform fmt` (+ init/validate when configured) | implemented |
| `application/archive.py` | deterministic zip | implemented |
| `application/dto.py`, `policy.py`, `errors.py` | outputs, authorization, API errors | implemented |
| `domain/entities.py` | jobs, source refs, reports | implemented |
| `domain/value_objects.py` | address, hash, formats | implemented |
| `domain/repositories.py` | job repository Protocols | implemented |
| `ports/inbound.py` | `TerraformPort.render` + DTOs (for `evidence`) | implemented |
| `ports/outbound.py` | catalog/warehouse/versions/artifact ports | implemented |
| `infrastructure/` | job repositories, R2/S3/local artifact store | implemented |
| `workflows/` | `ImportPlanWorkflow`, `ExportModuleWorkflow` + activities | implemented |
| `templates/` | module scaffold contract (no per-kind templates) | see [README](templates/README.md) |
| `adapters/` | catalog, warehouse, versions adapters | implemented |

## Public contract

```python
class TerraformPort(Protocol):
    async def render(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, target: str = "terraform"
    ) -> HclModuleDTO | None: ...
```

`HclModuleDTO.addresses` maps each rendered Terraform address (`aws_s3_bucket.invoices`) to its
component id. Other consumers (`evidence`) call `render` to get both the HCL bytes and that map;
the export job
adds validation, the zip and the artifact URL on top.

Outbound ports (`ports/outbound.py`):

- `WarehouseProposals` — head revision, propose, proposal lookup by change set.
- `CatalogKinds` — parent `via`, companions, allowed intents/actions/compiles, JSON Schema.
- `VersionSnapshots` — a version with its immutable revision documents.
- `ArtifactStore` — put/get objects, presigned URL.
- `JobLogs` — the import progress log (outbox rows).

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

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/projects/{project}/imports` | Start import (multipart `file` + `architecture`, `Idempotency-Key`) |
| `GET` | `/v1/imports/{import}` | Status + report + unmapped + proposal id |
| `GET` | `/v1/imports/{import}/logs?cursor=` | Progress log (`job.progress` outbox rows) |
| `POST` | `/v1/architectures/{a}/versions/{v}/exports` | Start export (`Idempotency-Key`, `{target}`) |
| `GET` | `/v1/exports/{export}` | Status + `bundleHash` + diagnostics + `downloadUrl` |
| `GET` | `/v1/exports/{export}/artifact` | The module zip |
| `GET` | `/v1/architectures/{a}/versions/{v}/terraform?layout=` | Render a version (preview, no job) |
| `GET` | `/v1/architectures/{a}/terraform?proposal=&layout=` | Render the live head, or a proposal's result (the Terraform page's Live view); `reviewed`/`planId`/`planStale` |
| `GET` | `/v1/architectures/{a}/terraform-plans` | Generation plans: `latest`, `approved`, `history` |
| `POST` | `/v1/architectures/{a}/terraform-plans/check` | Check a spec against the head (`{spec}` → issues) |
| `GET` | `/v1/architectures/{a}/terraform-plans/{p}` | One plan with its issues and staleness |
| `GET` | `/v1/architectures/{a}/terraform-plans/{p}/terraform` | Render the head with that plan's spec (review preview) |
| `POST` | `/v1/architectures/{a}/terraform-plans/{p}/approve` | Approve a draft that checks clean (engineer+) |
| `POST` | `/v1/architectures/{a}/terraform-plans/{p}/edit` | A person's edited spec → a new draft (`201`) |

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
| `terraform.plans` | `TerraformPlan` | `TerraformPlanRow` (PK `id`, migration `0017`) | — |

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

## Resolved questions

1. **Importer input:** `plan.json` only; HCL source positions stay `null` (`sourceRefs` carry the
   address). File/line needs an HCL parser — deferred.
2. **Terraform vs OpenTofu:** the syntax is identical; `target` accepts both, validation uses the
   `terraform` CLI (or a configured OpenTofu binary with the same flags).
3. **Sandbox runtime:** the job validates in-process with `fmt` (offline) and with `init`/`validate`
   when `TERRAFORM_PLUGIN_DIR` points at an installable provider cache.
4. **State handling:** none; the uploaded sanitized plan is the source of values.
5. **Mapping confidence:** ambiguous companions stay top-level; unmatched edges warn.
6. **Export granularity:** one file per kind (`lambda_function.tf`, `vpc.tf`, …) + `versions.tf`,
   `variables.tf`, `moved.tf`; deterministic and reviewable.
7. **`moved` blocks:** derived from the parent version by subject id.
8. **Import report:** fields on `terraform.import_jobs` (coverage/unmapped/redaction count), no new
   table; the progress log is the outbox.
9. **CloudFormation** is post-MVP and absent from the domain.
10. **Edge compilation:** code table keyed by `compiles` until the catalog fills `injects`.

## Related

- [Templates](templates/README.md)
- [Modules index](../README.md) · [Catalog](../catalog/README.md) · [Warehouse](../warehouse/README.md) · [Versions](../versions/README.md)
- [PRD import/export](../../../../docs/product_context/06-prd-v3.md)
- [Sync contracts §9](../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix)
- [Backend architecture](../../../docs/architecture.md)
