# `evidence` module — build plan (P5)

**Status:** **M1/M2 delivered and the node e2e is green (30 Nov 2026).** A real `orders-infra`
version was scanned on the execution node with `scanner:arm64-v1`: Checkov + Trivy + TFLint ran in
a gVisor sandbox, 51 findings (100% mapped to components), cost **$209.02**, no `AWS_*` in the
sandbox env, and the workspace was destroyed. **P5.1 is also delivered:** Trivy/TFLint/OPA
normalizers, finding waivers, fix→proposal, proposal cost-delta impact, and sanitized raw
artifacts/download. [README](README.md) remains the module contract.

**Tickets:** M-EV-01/02/03 · **Sources:** [mohamed-tasks.md](../../../../docs/backlog/mohamed-tasks.md)
· [mvp-execution-plan.md](../../../../docs/backlog/mvp-execution-plan.md) §P5 ·
[08 §3.5](../../../../docs/product_context/08-architecture-sync-contracts.md#35-evidence)
· [06 EV-1…EV-5](../../../../docs/product_context/06-prd-v3.md)

## Goal

A version can be scanned, its findings and cost are normalized and pinned to components, stored
append-only, and read through a stable API plus an `EvidencePort` for agents. Evidence never mutates
the graph, never receives cloud credentials, and never applies anything.

## Decisions

| # | Decision | Why |
| --- | --- | --- |
| D1 | **Cost = in-house `cost` module. No Infracost.** `Tool.INFRACOST` stays on the enum for historical rows; the empty normalizer was removed. | The engine shipped in phases 1–2; Infracost would add a network/key dependency and duplicate pricing. |
| D2 | **Baseline = render HCL + `tofu fmt -check` + Checkov + cost snapshot.** No plan/validate, Trivy, TFLint or OPA yet; `runs.plan_summary` stays null. | Checkov needs no providers/credentials; the exporter already validates HCL. |
| D3 | **One runner body, two triggers:** in-process when `EVIDENCE_TEMPORAL_ENABLED=false` (dev/test), `ScanWorkflow` when true. | `make dev` never needs a worker; deployment gets durable retries. |
| D4 | **Sandbox backends:** `local` (subprocess, dev/test) and `execution` (Go engine). Staging/production refuse `local` at run start. | The first slice works without a node; production isolation comes from the execution engine. |
| D5 | **Mapping:** `HclModuleDTO.addresses` (rendered address → component id) plus version `sourceRefs` as fallback. Unmapped findings stay architecture-level. | No live graph, no fuzzy matching, and the renderer owns the address. |
| D6 | **Content-addressed evidence:** evidence keys hash the canonical normalized record; findings upsert per `(org, version, fingerprint)`. A re-run appends nothing and returns the same ids. | EV-4 append-only + "re-run has no duplicates"; only `superseded_by`/finding status mutate. |
| D7 | **Run idempotency uses `core.idempotency_keys`**, not a new column. | Mirrors the export job; no schema churn. |
| D8 | **No warehouse writes.** Fixes/waivers/proposal-impact are deferred; every evidence row carries `version_id`. `versions.version_evidence` is untouched. | Evidence is a reader of the immutable version; the graph's only write path stays the change set. |
| D9 | **Reads** default to the latest completed run; `?version=` filters strictly. Findings are keyset-paginated with a severity summary. | Matches the backlog and gives the UI a stable "current evidence" view. |
| D10 | **Events** `job.progress`, `evidence.attached`, `run.finished` are written in the same transaction. | The relay/WS gateway already exist. |

## Delivered (M1)

| Area | Files / behaviour |
| --- | --- |
| Data | Migration `0007_evidence_findings` adds `uq_findings_org_id_version_id_fingerprint`; no new tables/columns. |
| Persistence | `infrastructure/repositories.py` — runs, steps, evidence (`ON CONFLICT` on the org/key), targets, findings upsert, cost estimates/lines. |
| Pipeline | `application/scan.py` — prepare (render, commands, steps, `job.progress`) and ingest (normalize, map, upsert, cost, statuses, events); `application/runner.py` — in-process `prepare → sandbox → ingest`, failures recorded on the run. |
| Normalizer | `normalizers/base.py` + `checkov.py` — failed checks only, severity map, address mapping, fingerprints, allowlisted payload (never `code_block`/`evaluations`), deterministic order. |
| Cost | `application/cost_snapshot.py` + `adapters/cost_adapter.py` — version snapshot → `CostPort.estimate`; cents sums exactly, residual on the largest line, unallocated separate, assumptions/hidden/unpriced/hints. |
| Mapping | `application/targets.py`; terraform `HclModuleDTO.addresses`; generic/unrenderable kinds are warnings. |
| Sandbox | `infrastructure/sandbox/local.py` — temp workspace, path guard, env allowlist (no `AWS_*`), no shell, timeouts, output cap; `execution` backend is the M2 child workflow. |
| API | `POST …/versions/{v}/runs` (202, `Idempotency-Key`), `GET /v1/runs/{r}`, `GET …/findings`, `GET …/estimate`; role/scope gates; tenant 404. |
| Port | `ports/inbound.py` `EvidencePort` + `ReadService` implementation and `get_evidence_port` in the composition root. |
| Cost module | `CostEstimate.price_date` (max SKU effective date) is frozen into the evidence snapshot. |
| Events | `job.progress`, `evidence.attached`, `run.finished` via `core.outbox_events`. |

## Exit gate (verified)

```bash
POST /v1/architectures/$A/versions/$V/runs  (Idempotency-Key) -> 202
GET  /v1/runs/$R                                              -> passed; render/fmt/checkov/cost steps
GET  /v1/architectures/$A/findings?version=$V                 -> finding with a cmp_ component
GET  /v1/architectures/$A/estimate?version=$V                 -> total == sum(lines), assumptions
same Idempotency-Key                                          -> same run id
new key, same scan                                            -> same evidence ids, no duplicate rows
```

`tests/integration/test_evidence_api.py` covers the gate, malformed Checkov output, cross-tenant
404, token scope, replay and the `EvidencePort`. Unit tests cover the normalizer, cost arithmetic,
source map and the local sandbox.

## P5.1 — evidence depth (delivered 30 Nov 2026)

| Area | What |
| --- | --- |
| Tools | Trivy config, TFLint (pre-initialised AWS ruleset) and conftest/OPA normalizers; optional steps that never discard Checkov findings. |
| Waivers | `POST /findings/{f}/waive` (reason + optional future expiry), `DELETE /findings/{f}/waiver`; expired/revoked waivers return to `open`. |
| Fixes | `POST /findings/{f}/fix` validates change ops through the warehouse and creates a **proposal**; never writes the graph. |
| Impact | `GET /proposals/{p}/impact` prices the live graph and the proposal's dry-run graph with the in-house engine; `findingsDelta` is `null`/`requires_scan` rather than invented. |
| Artifacts | Per-tool sanitizer (drops Checkov `code_block`/`evaluations`, Trivy `CauseMetadata.Code`, TFLint `callers`); `run.artifacts` + `GET /runs/{r}/artifacts/{name}` (local stream or presigned redirect). |
| Scanner | Image includes OpenTofu 1.13.10, Checkov 3.4.11, Trivy 0.76.2, TFLint 0.66.0 + AWS ruleset 0.50.0, conftest 0.71.1; published to `ghcr.io/mo7amedgom3a/octopoda-scanner:arm64-v1`. |
| Exporter fix | The e2e caught that rendered blocks were missing the `resource` keyword; `_emit` now emits `resource "<kind>" "<handle>"`. |

The node e2e used the temporary backend image and the `evidence-e2e-main` task queue; the released
control plane still needs the normal deploy of this revision. The scanner image is in GHCR and the
node's `EXEC_IMAGE_ALLOWLIST` points at GHCR.

## M2 — execution-engine sandbox (delivered; deployment noted below)

1. **Delivered:** Go `WriteWorkspaceFiles` (+ contract fixtures/tests) and the `scanner` allowlist
   default.
2. **Delivered:** `images/scanner/` (pinned OpenTofu + Checkov, no AWS CLI/credentials) and
   `make image-scanner`.
3. **Delivered:** `ImageKey.SCANNER`, `ScanWorkspaceService`, `execution.create_scan_workspace`,
   `SandboxRunWorkflow` (create → provision → write files → execute → destroy → statuses), a
   separate scan-workspace cap, and the time-skipping workflow tests.
4. **Delivered:** evidence's `ScanWorkflow` execution branch + `sandbox_child_input` contract
   fixture; scanner image published to GHCR; node allowlist set; real node e2e passed (no `AWS_*`,
   destroy, findings/cost on `orders-infra`).
5. Then: waivers/fixes, proposal impact deltas, Trivy/TFLint/OPA, raw artifacts, `version_evidence`,
   sync health/audit and the frontend evidence views (M-FE-08, blocked on FE-01/02/03).

## Hand-off

- Checkov exits `1` when it finds failures; that is a successful scan. Only non-0/1 exits or
  unparsable JSON fail the run.
- `runs.tool_versions` records the Checkov version and the normalizer version; bump
  `NORMALIZER_VERSION` when a mapping change alters output (it is part of every evidence key).
- Cost is best-effort: unsupported providers/regions or a cost failure mark the step
  failed/skipped but do not discard findings or fail the run.
- The local sandbox is **not** a security boundary; it is refused in staging/production at run
  start. Deployments must set `EVIDENCE_SANDBOX_BACKEND=execution`.
