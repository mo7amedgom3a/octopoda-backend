# `terraform` module — build plan (import → render → packaging)

**Status:** delivered (29 Nov 2026) · **Contract:** [README](README.md) · [templates](templates/README.md)
**Phases:** **A** import (P4, M-INT-02 → M-TF-01) · **B** HCL rendering (P5, M-TF-02 T1) · **C** export jobs/artifacts (P6, M-TF-02 T2)
**Specs:** [08 §4.3](../../../../docs/product_context/08-architecture-sync-contracts.md) · [08 §5](../../../../docs/product_context/08-architecture-sync-contracts.md#5-adapter-contract) · [06 IM-1…IM-4](../../../../docs/product_context/06-prd-v3.md)

## Goal

A real `plan.json` becomes a reviewable graph through the **proposal path**, and that graph renders
back to **deterministic, validating HCL**. No route writes graph tables, no secret or account id
lands in the database, no apply, no cloud credentials.

## Exit gates (all verified by tests)

| # | Gate | Test |
| --- | --- | --- |
| A1 | Upload → `202` → job `succeeded`, coverage `23/25`, two generic kinds | `test_terraform_import.py` |
| A2 | Accepting the import proposal creates a version | `test_terraform_import.py` |
| A3 | Same `Idempotency-Key` replays; different bytes → `409` | `test_terraform_import.py` |
| A4 | `/logs` returns `sanitize → map → propose → done` | `test_terraform_import.py` |
| A5 | No fixture secret or account id in jobs/proposals/change sets/revisions (scanned) | `test_terraform_import.py` |
| B1 | Render is `fmt`-clean and byte-identical across runs | `test_terraform_exporter.py` |
| B2 | Every `compiles` value has a compiler; generic kinds are warnings | `test_terraform_exporter.py` |
| B3 | A redacted secret becomes `var.…` + `variables.tf` (`sensitive = true`) | `test_terraform_exporter.py` |
| C1 | `POST exports` → `202` → `succeeded`, zip downloadable, manifest hash set | `test_terraform_export.py` |
| C2 | Second export of the same version is byte-identical | `test_terraform_export.py` |
| C3 | Export idempotency replays, different key creates a job, cross-tenant is `404` | `test_terraform_export.py` |

## Starting point (verified before the build)

| Thing | State |
| --- | --- |
| Baseline | 445 tests, lint/mypy/import-contracts green, 34 API paths |
| Domain + tables | `ImportJob`, `ExportJob`, `FileOwnership`; `terraform.*` tables and indexes already existed → **no migration in A, B or C** |
| Proposal path | `WarehousePort.propose` + `source="terraform-import"` → `origin=import`, authority `terraform` |
| Catalog | 18 kinds, `containment_rules.via_attribute` seeded, `companion_rules` seeded, `connection_implementations.injects` always `{}` |
| Provider surface | `catalog/aws/6.36.0/*.attributes.json` with nested blocks, `required/optional/computed/sensitive` |
| Fixture tooling | `terraform` 1.17.1 + `hashicorp/aws 6.36.0` cache → offline `init`, `plan -refresh=false`, `show -json` |

## Decisions

### Phase A — import (P4-1…P4-12 kept; A-1…A-6 correct what the build found)

| # | Decision | Why |
| --- | --- | --- |
| **P4-1** | Always propose, never apply. | 08 §Proposals; the empty-graph case is one accept. |
| **P4-2** | A synthetic **`generic`** kind (`synthetic: true`, free-form schema, `role: helper`). | The warehouse validates kinds against the catalog; unknown types need a home (I10). |
| **P4-3** | Resolve references through `configuration…expressions.<attr>.references`, not ids. | A pre-apply plan has `id: null` (verified). |
| **P4-4** | `ownedById` on `component.add`, validated against the owner kind's `companions`. | Companions cannot be folded otherwise. |
| **P4-5** | Object storage is optional and **R2-first** (S3 fallback, then disk); a configured-but-down bucket does not fail an upload. | The project already owns the R2 account; the demo and tests never need LocalStack, and the runner keeps the plan in memory when storage is unavailable. |
| **P4-6** | One activity `run_import(job_id)`, callable from Temporal **or** in-process. | The API cannot depend on a worker running the same revision; `terraform_temporal_enabled` selects it. |
| **P4-7** | Fixture in `octopoda-backend/examples/orders-infra/`. | The backend is its own git repo. |
| **P4-8** | Coverage counts `create`/`update` changes only. | A plan lists unchanged resources too. |
| **P4-9** | `source_refs = [{type: terraform, address, module}]`; no file/line. | The plan format has no source positions. |
| **P4-10** | Validate the upload before creating the row (`422`). | A malformed file must not leave a job that can only fail. |
| **P4-11** | `job.progress` 20/60/90/100, written to the outbox at each step. | The relay and socket already exist; `/logs` reads the same rows. |
| **P4-12** | Conflicts surface as a proposal/validation failure, never a silent write. | P2 authority rules apply unchanged. |
| **A-1** | Parents come from `KindDTO.parents` (`{kind, via, required}`), not a hard-coded table. | The 12 containment rows are seeded; one reader, no drift. |
| **A-2** | `proposalId` is resolved through `WarehousePort.proposal_for_change_set`. | No column, no migration. |
| **A-3** | The sanitizer uses **`after_sensitive`/`before_sensitive`** (there is no `sensitive_values` key) **plus** a key regex **plus** ARN account ids → `000000000000`; secrets → `***` with their paths recorded. | The provider does not flag Lambda env vars: flags alone are insufficient; a placeholder keeps ARNs valid. |
| **A-4** | Plan block-lists are normalized to the schema shape (`environment: [{"variables": …}]` → object). | Verified shape; single-nesting blocks are objects in JSON Schema. |
| **A-5** | `/imports/{id}/logs` is derived from `core.outbox_events` (7-day retention). | No new table. |
| **A-6** | `quarantined` only when a credential pattern survives sanitization. | Quarantine means a security stop, not a crash. |

### Phase B — rendering (B-1…B-8)

| # | Decision | Why |
| --- | --- | --- |
| **B-1** | **Schema-driven emitter, not per-kind `.tf.tmpl`.** | A template listing 8 fields would silently drop the other 32 the import preserved. One path covers 19 kinds; output is `fmt`-canonical. `templates/` keeps the module scaffold only. |
| **B-2** | Blocks are annotated in the JSON Schema (`x-tf-block: single|list|set|map`). | A schema cannot otherwise tell `vpc_config { … }` from `tags = { … }`. |
| **B-3** | References, not literals: `via` → `<parent>.<id|arn|name>`; companions wire `role`/`db_subnet_group_name`/`parameter_group_name`/SG lists. | Hard-coded ARNs would diff on every apply. |
| **B-4** | Edge compilation is a **closed table keyed by the catalog's `compiles`** (`env_ref`, `iam_statement`, `sg_attachment` compiled; the rest warn). `injects` stays `{}`. | Catalog declares *which* pairs are legal, the exporter owns *how*; uncovered compiles warn instead of vanishing. |
| **B-5** | `TerraformPort.render(org, arch, version, target)` is pure; versions arrive through a new `VersionSnapshots` read port. | `evidence` needs HCL bytes with no HTTP and no job. |
| **B-6** | Redacted attributes become `var.<kind>_<handle>_<path>` + a `variables.tf` entry (`sensitive = true`). | No secret in generated code. |
| **B-7** | `generic` components are omitted **with a warning diagnostic**. | `null_resource` is forbidden; the report lists them. |
| **B-8** | Validation is separate: `fmt` always (offline), `init`/`validate` only with `TERRAFORM_PLUGIN_DIR`. | The renderer must stay pure and offline-testable. |

### Phase C — jobs and artifacts (C-1…C-6)

| # | Decision | Why |
| --- | --- | --- |
| **C-1** | Export idempotency uses `core.idempotency_keys` (`scope` + `sha256(version:target)`). | N1: work-starting POSTs; `export_jobs` gets no key column. |
| **C-2** | Artifacts via `ArtifactStorePort`: **R2** when configured (private bucket or the assets bucket), S3 fallback, else `var/artifacts/`; presigned URL or the authenticated stream. | One deployment shape: presigned R2 URLs with no extra bucket, and no object storage for tests. |
| **C-3** | Deterministic zip (sorted entries, fixed timestamp) and `bundle_hash = sha256(zip)`. | "Export twice → identical bytes" is a gate. |
| **C-4** | `fmt` failure fails the job; `init`/`validate` run when a plugin dir is configured; otherwise `diagnostics` says `fmt`. | Unvalidated is explicit, never silent. |
| **C-5** | `moved {}` comes from the parent version: same subject id, different address. | Rename detection needs identity, not diffing text. |
| **C-6** | `ExportTarget.MERMAID/OCTO` → `422 OCTO_TF_422_TARGET`. | Partial targets must not silently no-op. |

## Delivered

| Area | Files |
| --- | --- |
| Catalog | `definitions/aws/generic.yaml`, `synthetic`/`role` in the definition model, `KindDTO.parents`, `x-tf-block` annotations |
| Fixture | `examples/orders-infra/` (7 `.tf` + committed `plan.json` + README) |
| Warehouse | `ownedById` and `extensions` on `component.add`, ownership validator, `proposal_for_change_set` |
| Versions | `VersionSnapshots` read port + `VersionsService.snapshot()` |
| Terraform | `sanitizer.py`, `importer.py`, `hcl.py`, `exporter.py`, `validation.py`, `archive.py`, `export_runner.py`, `runner.py`, `services.py`, adapters, repositories, activity/workflow, 6 routes |
| Core | real `storage/s3.py`, `core/db/idempotency.py`, `IdPrefix.IMPORT/EXPORT`, artifact store |
| Tests | 626 total (67 in this module): sanitizer 15, importer 15, HCL 7, exporter 8, artifacts 9, import API 8, export API 5, catalog/warehouse/versions additions. The suite also grew with a parallel cost-engine module. |

## API

| Method | Path | Auth | Success |
| --- | --- | --- | --- |
| `POST` | `/v1/projects/{project}/imports` | `arch:write` | `202` job (multipart `file` + `architecture`, `Idempotency-Key`) |
| `GET` | `/v1/imports/{import}` | `arch:read` | status, coverage, unmapped, `changeSetId`, `proposalId` |
| `GET` | `/v1/imports/{import}/logs` | `arch:read` | progress events (keyset cursor) |
| `POST` | `/v1/architectures/{a}/versions/{v}/exports` | `arch:read` | `202` job (`Idempotency-Key`, `{target}`) |
| `GET` | `/v1/exports/{export}` | `arch:read` | status, `bundleHash`, diagnostics, `downloadUrl` |
| `GET` | `/v1/exports/{export}/artifact` | `arch:read` | the zip |

Errors: `OCTO_TF_422_PLAN`, `OCTO_TF_422_TARGET`, `OCTO_TF_404_NOT_FOUND`, `OCTO_TF_403_FORBIDDEN`,
`OCTO_TF_409_IDEMPOTENCY_MISMATCH`, `OCTO_TF_409_EXPORT_MISSING`, `OCTO_TF_422_QUARANTINED`.

## Verification

```bash
cd octopoda-backend && make lint && make test            # 626 passed
make catalog-check && make seed-catalog                   # 19 kinds
make openapi && cd ../octopoda-front && OPENAPI_URL=../octopoda-backend/openapi.json pnpm gen:api && pnpm typecheck
```

The fixture is regenerated offline with `terraform init -plugin-dir ~/.terraform.d/plugin-cache`,
`plan -refresh=false`, `show -json` (see `examples/orders-infra/README.md`).

## Hand-off

- **Evidence (P5):** call `TerraformPort.render(org, arch, version)`; the module writes no
  artifact. `HclModuleDTO.addresses` (rendered address → component id) was added for finding
  mapping; generic/unrenderable kinds are absent and stay architecture-level.
- **Git (P6):** `file_ownership` and `ImportSource.CI` are modelled and deferred; the execution path
  is the same runner with a commit sha.
- **Catalog:** fill `connection_implementations.injects` to move edge compilation from code to data;
  the coverage test in `test_terraform_exporter.py` fails if a compiled value becomes unhandled.
- **Object storage:** R2 credentials make plans/bundles remote and `GET /exports/{id}` return a
  presigned URL; set a private `R2_ARTIFACTS_BUCKET` in production.
- **Full validation:** set `TERRAFORM_PLUGIN_DIR` where the pinned provider is installable; the job
  then runs `init -backend=false` + `validate` and stores the CLI diagnostics.
