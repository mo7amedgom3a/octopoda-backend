# `evidence` module

> **Status: scaffold.** Registered as the `evidence` context. Run/evidence domain and services
> are stubs; the five normalizer files are empty; workflows are stubs. This README is the
> design contract.

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers exist; see [Data ownership](#data-ownership). Repositories,
> services and routes are still stubs.

Owns **append-only evidence** about an architecture version: findings from security/policy
tools, cost estimates, run status and artifacts. Evidence is pinned to components/edges where
possible and never mutates the graph.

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
| `module.py` | `ModuleSpec` (workflows not registered yet) | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Run/evidence/finding/cost schemas | stub |
| `application/services.py` | Start run, list evidence, fix/waive | stub |
| `application/normalizers/` | Per-tool normalizers | empty; see [README](application/normalizers/README.md) |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | Evidence, finding, run, estimate | implemented |
| `domain/value_objects.py` | Severity, rule ID, money, target | implemented |
| `domain/repositories.py` | Evidence/run repository ports | stub |
| `ports/inbound.py` | Evidence facade | stub |
| `ports/outbound.py` | Warehouse/versions/terraform/storage/sync | stub |
| `infrastructure/` | Persistence, artifact store | stub |
| `workflows/` | Model-run workflow + activities | stub |

## Public contract (target)

```python
class EvidenceFacade(Protocol):
    async def start_run(self, cmd: StartRun) -> ModelRunDTO: ...
    async def get_run(self, run_id: str) -> ModelRunDTO: ...
    async def list_evidence(self, query: EvidenceQuery) -> Page[EvidenceDTO]: ...
    async def findings_for_version(self, version_id: str) -> Sequence[FindingDTO]: ...
    async def estimate_for_version(self, version_id: str) -> CostEstimateDTO | None: ...
    async def propose_fix(self, finding_id: str, actor: ActorRef) -> ProposalRef: ...
    async def waive(self, finding_id: str, waiver: WaiverInput, actor: ActorRef) -> FindingDTO: ...
```

Outbound ports: `VersionsPort`, `WarehousePort` (targets + proposal), `TerraformPort` (render
HCL), `ArtifactStorePort`, `SyncPort`, `AuditPort`.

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

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/orgs/{orgId}/architectures/{a}/versions/{v}/runs` | Start a model/emulated run |
| `GET` | `/v1/runs/{runId}` | Status/steps/results |
| `GET` | `/v1/runs/{runId}/logs?cursor=` | Log lines |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/versions/{v}/findings` | Findings by severity/target |
| `POST` | `/v1/findings/{findingId}/fix` | Create a proposal from a fix |
| `POST` | `/v1/findings/{findingId}/waive` | Waive with reason/expiry |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/versions/{v}/estimate` | Cost estimate |

Contract: [API/data structures](../../../../docs/product_context/api-data-structure.md).

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `job.progress` | Run step changes | UI, `git_integration` |
| `evidence.attached` | Evidence appended | UI, versions/read models, `sync` |
| `run.finished` | Run terminal state | UI, `sync`, PR comment |
| `finding.fixed` / `finding.waived` | Status change | UI, audit |

Temporal workflow: **`ModelRunWorkflow`**

```
resolve snapshot → render HCL → [plan, checkov, trivy, tflint, opa] + cost estimate (cost port) → normalize
→ map targets → append evidence → summarize → store artifacts
```

Steps run as activities with explicit timeouts/retries; the workflow is deterministic; partial
failure records which steps succeeded and preserves their evidence. Workflow ID = run ID.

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
- Cost: per-node + unallocated = total; currency/cents; assumptions persisted.
- Orphan retention on component deletion.
- Waiver expiry and audit; fix creates a proposal, not a graph write.
- Workflow: step failure status, partial artifacts, cancellation.
- Tenant isolation and signed URL expiry.
- Performance: run ≤60 s for the golden set (where feasible).

## Open questions / next steps

1. **Sandbox ownership:** is it a separate module/service or a worker activity? Keep the
   `evidence` domain free of runtime details.
2. **Tool versions/licensing:** pin Checkov/Trivy/TFLint/OPA/Infracost versions; confirm SaaS
   licences (product risk).
3. **Cost basis:** `cost` module estimates vs measured proofs later; keep `basis` and assumptions.
4. **Findings as first-class vs evidence rows:** current model uses a mutable display/status
   layer over immutable evidence. Confirm the split.
5. **Fix templates:** where do they live (catalog/policy rules) and how are they validated?
6. **Policy packs:** org-specific OPA bundles are post-MVP; design the port so they can be
   added without reshaping evidence.
7. **`verified` flag:** defined by the proof lab (post-MVP); keep it nullable in MVP.
8. **Log retention:** cap run logs and store large logs in S3 with cursors.

## Related

- [Normalizers](application/normalizers/README.md)
- [Modules index](../README.md) · [Versions](../versions/README.md) · [Terraform](../terraform/README.md)
- [Sync contracts §3.5](../../../../docs/product_context/08-architecture-sync-contracts.md#35-evidence)
- [PRD EV-1…EV-4](../../../../docs/product_context/06-prd-v3.md)
- [Backend architecture](../../../docs/architecture.md)
