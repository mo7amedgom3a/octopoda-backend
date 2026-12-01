# `evidence` module

> **Status (30 Nov 2026): M1/M2 and P5.1 delivered; node e2e green.** Checkov, Trivy, TFLint and
> OPA normalizers, in-house cost snapshots, findings/estimate APIs, waivers, fix→proposal,
> proposal cost-delta impact, sanitized raw artifacts and the `EvidencePort` are live. A real
> `orders-infra` scan on the execution node produced 51 findings (100% mapped), a $209.02 estimate,
> no `AWS_*` in the sandbox env, and destroyed the workspace. See [PLAN.md](PLAN.md).
> **1 Dec 2026:** findings delta between versions: `GET /v1/architectures/{a}/findings/delta?from=&to=`
> (`ver_…`, `3` or `v3`) and `FindingsDeltaPort`. Pure `domain/delta.py` compares open/waived
> findings by fingerprint: new, fixed, unchanged, waived; `complete=false` when a version has no
> finished scan. git_integration's version-range PR comment consumes it.
> [Evidence page screenshot](../../../../docs/screenshots/evidence-page.png).
>
> Data layer: domain entities, value objects (enums + JSONB documents), ORM rows and mappers exist.
> Repositories, services, routes and workflows are implemented; no new tables were needed
> (migration `0007` adds one unique index).

Owns **append-only evidence** about an architecture version: findings from security/policy
tools, cost estimates, run status and artifacts. Evidence is pinned to components/edges where
possible and never mutates the graph, never receives cloud credentials, and never applies.


## Why it exists

A warehouse that only stores intent is a drawing tool. Teams need deterministic proof that the
model is safe, compliant and affordable, produced by real tools (Checkov, Trivy, TFLint,
OPA/Conftest, Infracost) and attached to the exact component/edge. Evidence is how the product
earns trust.

Product references: [EV-1…EV-5](../../../../docs/product_context/06-prd-v3.md),
[08 §3.5](../../../../docs/product_context/08-architecture-sync-contracts.md#35-evidence),
[high-level §6.2](../../../../docs/product_context/high-level.md).

## Responsibilities

- Start **model runs** / scans for a version as durable Temporal workflows.
- Execute (via sandbox activities) or ingest results from:
  - Terraform/OpenTofu `fmt`, `init -backend=false`, `validate`, `plan`,
  - Checkov (IaC security),
  - Trivy (vulnerabilities/misconfig),
  - TFLint (linting),
  - OPA/Conftest (org policy),
  - cost estimate from Octopoda's in-house engine (`cost` module; no Infracost).
- Normalize each tool’s output into a **stable evidence schema**: tool, rule ID, severity,
  title, target refs, message, frameworks, payload, observed time.
- Map findings to **component/edge IDs**; keep unmapped findings as architecture-level.
- Append immutable evidence records; dedupe by `(source, sourceVersion, targetRefs, observedAt)`
  or an explicit idempotency key; a new run supersedes the display, not the history.
- Store per-component and total **cost estimates**, with basis/assumptions; keep unallocated
  cost visible.
- Track run/step status, timings, plan summary, artifacts and log cursors.
- Compute version evidence summaries (severity counts, verified flag when a proof passes).
- Support **waive** with a reason/expiry and **fix** (turn a fix template into a warehouse
  proposal).
- Preserve evidence when components are deleted: mark orphaned, retain for audit.
- Report run health to `sync`.

## Boundaries (what it does not do)

- **Does not mutate the graph.** Fixes are proposals via `warehouse`; evidence never edits a
  component.
- **Does not render HCL/DSL.** It asks `terraform`/`versions` for the generated HCL/snapshot.
- **Does not execute Terraform apply or touch a cloud account.** Sandbox runs are
  credential-free plan/scan only.
- **Does not own the sandbox runtime.** It calls a worker/activity interface; the runtime
  (Docker/gVisor later) is infrastructure.
- **Does not own policy authoring.** Policy rules may come from the catalog or an org pack;
  evaluation is a tool/activity.
- **Does not own cost pricing data or the cost engine.** The `cost` module prices services and
  hidden costs from its own SKU catalog; evidence stores estimate snapshots per version.
- **Does not modify source repositories or push fixes.** A fix becomes a proposal/PR elsewhere.
- **Does not store secrets or raw sensitive plan values.** Sanitization happens in `terraform`;
  evidence stores only normalized findings/artifacts with safe fields.
- **Does not own versions or audit.** It references versions; audit records actions.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `Evidence` | Immutable record | `evd_…`; at least one target ref; append-only |
| `EvidenceType` | `finding`, `cost_estimate`, `plan_summary`, `scan_summary`, `artifact` | Extensible; unknown preserved |
| `Tool` | `checkov`, `trivy`, `tflint`, `opa`, `infracost`, `opentofu`, `octopoda` | Source + version recorded |
| `Finding` | Normalized issue | Stable code, severity, target, message, frameworks, fix |
| `Severity` | `critical`, `high`, `medium`, `low`, `info` | Normalized per tool |
| `TargetRef` | Component/edge/architecture/version | At least one; unresolved allowed but visible |
| `CostEstimate` | Monthly estimate | Total, basis (`estimate`/`measured`), assumptions, lines by node |
| `Money` | `{amountCents, currency}` | Integer cents; no floats |
| `ModelRun` | Durable run | `run_…`; version; kind (`model`/`emulated`); status; steps |
| `RunStep` | Step status | `plan`, `checkov`, `trivy`, `tflint`, `opa`, `infracost`, `localstack` |
| `ArtifactRef` | S3 object | Name, signed URL, size/hash |
| `Waiver` | Accepted exception | Reason, expiry, actor; audited; does not delete evidence |
| `FixProposal` | One-click fix | Change ops + title; submitted to warehouse |

### Evidence lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: run requested
    queued --> running: worker starts
    running --> passed: all required steps pass
    running --> failed: a step fails
    running --> error: infra/tool error
    running --> cancelled: user cancels
    passed --> superseded: newer run for same version/tool
    failed --> superseded: newer run
```

A run is metadata; evidence rows are immutable. “Superseded” affects display only.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` (router, `ScanWorkflow`, activities) | wired |
| `api/router.py` | Run/findings/estimate routes | implemented |
| `api/schemas.py` | Run/step/finding/estimate schemas (camelCase) | implemented |
| `application/services.py` | `RunService` (idempotent start/enqueue) + `ReadService`/`EvidencePort` | implemented |
| `application/scan.py`, `runner.py` | Prepare → sandbox → ingest; in-process runner + Temporal activities | implemented |
| `application/normalizers/` | Checkov normalizer + shared contract | Checkov implemented; Trivy/TFLint/OPA deferred |
| `application/cost_snapshot.py` | In-house `cost` engine → immutable estimate/lines | implemented |
| `application/targets.py` | Rendered address / source ref → component | implemented |
| `application/dto.py`, `policy.py` | Views + auth/error codes | implemented |
| `domain/entities.py` | Evidence, finding, run, estimate | implemented |
| `domain/value_objects.py` | Severity, rule ID, money, target, cost assumptions | implemented |
| `domain/repositories.py` | Evidence/run repository ports | implemented |
| `ports/inbound.py` | `EvidencePort` + DTOs | implemented |
| `ports/outbound.py` | Renderer, version graph, pricer, sandbox, architecture reader | implemented |
| `adapters/` | Terraform / versions / cost / projects inbound-port adapters | implemented |
| `infrastructure/` | SQL repositories + local sandbox | implemented (artifacts deferred) |
| `workflows/` | `ScanWorkflow` + prepare/run/ingest/fail activities | implemented |

## Public contract

```python
class EvidencePort(Protocol):
    async def get_findings(
        self, org_id, architecture_id, *, version_id=None, severity=None
    ) -> list[FindingDTO]: ...
    async def get_estimate(self, org_id, architecture_id, *, version_id=None) -> EstimateDTO | None: ...
```

Outbound ports: `HclRenderer`, `VersionGraphSource`, `Pricer`, `ArchitectureReader`,
`SandboxRunner`. Adapters translate `TerraformPort`, `VersionSnapshots`, `CostPort` and
`ProjectsFacade`; the application never imports another module.


## Use cases and business rules

1. **Start run**
   - Requires a version, tool/profile, and actor/scope.
   - Idempotent by `(version_id, tool_set, profile, idempotency_key)`; return existing running
     run instead of duplicating.
   - Resolve the version snapshot and render HCL via `terraform`.
   - Start `ModelRunWorkflow`; persist run/steps; return `202`.
2. **Plan/validate** — run in sandbox credential-free; record plan summary (add/change/destroy);
   fail the run with diagnostics if validation fails.
3. **Scan** — run each tool; capture stdout/stderr/artifacts; normalize via the tool adapter;
   never parse logs with an LLM.
4. **Normalize**
   - Stable fields: `ruleId`, `tool`, `severity`, `title`, `message`, `targetRefs`, `frameworks`,
     `payload`, `observedAt`, `sourceVersion`.
   - Map file/line/resource address → component/edge using the source map/version graph.
   - Unmapped → architecture-level evidence with a reason; never dropped.
   - Deduplicate by idempotency key; preserve the raw normalized payload (safe fields only).
5. **Append** — insert immutable evidence rows; link to version; update the display index
   (“latest per rule/target”). Never update old evidence.
6. **Cost** — store total + per-node lines + assumptions (`requests`, `rps`, region); unallocated
   cost separate; mark basis (`estimate`/`measured`).
7. **Summary** — severity counts, finding count, estimate total, `verified` only when a proof
   passed on the exact `graphHash` (proof lab later).
8. **Waive** — reason, expiry, actor; audited; finding remains but is marked waived for display;
   expire automatically.
9. **Fix** — validate the finding’s fix template; create a proposal through warehouse; never
   edit the graph directly.
10. **Orphan retention** — when a component is soft-deleted, keep evidence and mark orphaned;
    never cascade-delete.
11. **Cancel** — stop a run; mark steps cancelled; keep partial artifacts (clearly labelled).
12. **Re-run** — a new run, new evidence; never overwrite.

## Severity normalization

| Tool | Native | Normalized mapping |
| --- | --- | --- |
| Checkov | `CRITICAL/HIGH/MEDIUM/LOW` | direct, lowercase |
| Trivy | `CRITICAL/HIGH/MEDIUM/LOW/UNKNOWN` | unknown → `info` |
| TFLint | `ERROR/WARNING/NOTICE` | error → `high`, warning → `medium`, notice → `low` |
| OPA | policy-defined (`deny`/`warn`) | deny → `high` (or policy severity), warn → `medium` |
| Cost engine (`cost` module) | no findings | cost estimate only |
| Octopoda | `OCTO_*` rules | direct |

The mapping table lives with the normalizers and must be versioned/tested.

## API (implemented)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/v1/architectures/{a}/versions/{v}/runs` | engineer / `runs:write` | `202` baseline scan; `Idempotency-Key` required |
| `GET` | `/v1/runs/{run}` | viewer / `evidence:read` | status, steps, finding/cost summary |
| `GET` | `/v1/architectures/{a}/findings?version=&severity=&cursor=&limit=` | viewer / `evidence:read` | findings page + severity summary; latest completed run when `version` is omitted |
| `GET` | `/v1/architectures/{a}/estimate?version=` | viewer / `evidence:read` | latest estimate + lines + assumptions (`404` when none) |
| `GET` | `/v1/findings/{f}` | viewer / `evidence:read` | one finding + its active waiver |
| `POST` | `/v1/findings/{f}/waive` | engineer / `arch:write` | waive with reason + optional expiry |
| `DELETE` | `/v1/findings/{f}/waiver` | engineer / `arch:write` | revoke the active waiver |
| `POST` | `/v1/findings/{f}/fix` | engineer / `arch:propose` | fix → warehouse proposal (`Idempotency-Key`) |
| `GET` | `/v1/proposals/{p}/impact` | viewer / `evidence:read` | current vs planned cost delta; findings delta marked `requires_scan` |
| `GET` | `/v1/runs/{r}/artifacts/{name}` | viewer / `evidence:read` | sanitized raw tool JSON (stream or presigned redirect) |

Errors: `OCTO_EV_403_FORBIDDEN`, `OCTO_EV_404_NOT_FOUND`, `OCTO_EV_404_ESTIMATE`,
`OCTO_EV_409_IDEMPOTENCY_MISMATCH`, `OCTO_EV_409_RUN_STATE`, `OCTO_EV_422_TOOL_OUTPUT`,
`OCTO_EV_503_SANDBOX_UNAVAILABLE`. Cross-tenant and project-pinned-token reads are `404`.

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `job.progress` | Prepare/ingest milestones | UI |
| `evidence.attached` | Evidence + findings appended | UI, versions/read models, `sync` |
| `run.finished` | Run terminal state | UI, `sync`, PR comment |

Temporal workflow **`ScanWorkflow`** (in-process when `EVIDENCE_TEMPORAL_ENABLED=false`):

```
prepare (render HCL → plan files/commands → step rows → job.progress)
  → execution child SandboxRunWorkflow  |  local sandbox activity
  → ingest (normalize → map → upsert evidence/findings → cost snapshot → statuses → events)
```

Failures call a `fail_run` activity; successfully completed steps keep their evidence. Workflow id
= `evidence-{run_id}`; the execution child is `sandbox-scan-{run_id}`.

## Data ownership

Implemented in Postgres schema **`evidence`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#evidence).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `evidence.cost_estimates` | `CostEstimate` | `CostEstimateRow` (PK `id`) | — |
| `evidence.cost_lines` | `CostLine` | `CostLineRow` (PK `id`) | — |
| `evidence.evidence` | `Evidence` | `EvidenceRow` (PK `id`) | `(org_id, idempotency_key)` |
| `evidence.evidence_targets` | `EvidenceTarget` | `EvidenceTargetRow` (PK `evidence_id, target_type, target_id`) | — |
| `evidence.finding_waivers` | `FindingWaiver` | `FindingWaiverRow` (PK `id`) | — |
| `evidence.findings` | `Finding` | `FindingRow` (PK `id`) | — |
| `evidence.run_steps` | `RunStep` | `RunStepRow` (PK `id`) | `(run_id, name, attempt)` |
| `evidence.runs` | `Run` | `RunRow` (PK `id`) | — |

## Dependencies and collaboration

- **Consumes:** `versions` (snapshot/version), `terraform` (HCL), `warehouse` (targets + fix
  proposals), `catalog` (policy/cost metadata), `sync` (health), object storage, sandbox.
- **Exposed to:** `versions`/`git_integration` (summaries/deltas), `ui_schema`, `agents`/`mcp`
  (read evidence), API/UI.
- **Never:** writes graph, owns versions, stores cloud credentials, runs apply.
- **Flow:** UI/CI → `EvidenceFacade.start_run` → workflow → sandbox tools → normalizers →
  evidence append → events → PR comment/UI.

## Invariants and security

- Evidence is immutable and append-only; no `UPDATE`/`DELETE` in normal operation.
- Every record has at least one target (component/edge/architecture/version).
- Unknown targets are retained as architecture-level, not dropped.
- Stable codes/severity mapping; same run + tool + payload is idempotent.
- No secrets or raw sensitive plan values in evidence/artifacts/logs.
- Sandbox runs have zero cloud credentials and restricted egress.
- Fixes are proposals; waivers are audited and expire.
- Tenant scope on runs/evidence/artifacts; signed URLs are short-lived.
- Cost is an estimate with explicit assumptions, never presented as a bill.
- No LLM normalizes scanner output; deterministic parsers only.

## Testing focus

- Normalizers: golden output per tool version; severity mapping; target mapping; unknown
  targets; empty/malformed output; deterministic ordering.
- Mapping coverage ≥90% of findings in the golden set; unmapped visible.
- Idempotency: rerunning the same run/tool payload appends no duplicate; a new run creates new
  evidence and supersedes display.
- Append-only enforcement (no updates/deletes).
- Cost: per-line cents sum exactly to the total; unallocated separate; currency/cents; assumptions persisted.
- Orphan retention on component deletion (rows are never cascade-deleted).
- Waiver expiry and audit; fix creates a proposal, not a graph write.
- Workflow: step failure status, partial artifacts, cancellation.
- Tenant isolation and signed URL expiry.
- Performance: run ≤60 s for the golden set (where feasible).

## Resolved questions and what remains

1. **Sandbox ownership — resolved.** The execution engine owns the runtime; evidence selects
   `local` (dev/test) or `execution` (Go engine child workflow). The domain stays runtime-free.
   The execution backend is M2 in [PLAN.md](PLAN.md).
2. **Cost basis — resolved.** The in-house `cost` module is the pricing source; Infracost is not
   used. Evidence stores `basis=estimate`, `price_date`, the price-book fingerprint and
   assumptions. Measured proofs remain a Phase 3 idea.
3. **Findings vs evidence — confirmed.** Evidence rows are immutable and content-addressed;
   `findings` is the mutable display/status layer, upserted per `(org, version, fingerprint)`.
4. **Source map — resolved.** `TerraformPort.render` returns rendered addresses; version
   `sourceRefs` is the fallback. No live-graph read, no fuzzy matching.
5. **P5.1 delivered (30 Nov 2026):** finding waivers/fixes, proposal **cost** delta, sanitized raw
   artifacts (local/R2/S3), Trivy/TFLint/OPA, the evidence page, and the node e2e. **Still open:**
   a findings delta for proposal impact and the regular deployment of this revision.
6. **1 Dec 2026:** version findings delta (`GET …/findings/delta`), `sync`/`audit` integration,
   **auto-scan** and **orphans** (`application/auto_scan.py`): projects opt in with
   `PUT /v1/projects/{p}/scan-policy {autoScan: true}` (admin). An API-lifespan sweeper
   (`EVIDENCE_AUTO_SCAN_ENABLED`, off by default, on in `.env.example`) reads each architecture's
   newest version once it has been quiet for `EVIDENCE_AUTO_SCAN_QUIET_SECONDS` (60), marks
   findings whose component/connection is gone (`orphaned_at`, cleared if the same id returns), and
   starts a `version.created` scan as the system actor when the project opted in, the version has
   no run and no scan of that architecture is queued/running (max 3 starts per tick; busy heads
   stay `scan_pending`). Intermediate versions of a burst are never scanned. One sweeper per tick
   across replicas (advisory lock). Tables: `scan_policies`, `version_watch` (migration `0009`).

## Related

- [Normalizers](application/normalizers/README.md)
- [Modules index](../README.md) · [Versions](../versions/README.md) · [Terraform](../terraform/README.md)
- [Sync contracts §3.5](../../../../docs/product_context/08-architecture-sync-contracts.md#35-evidence)
- [PRD EV-1…EV-4](../../../../docs/product_context/06-prd-v3.md)
- [Backend architecture](../../../docs/architecture.md)
