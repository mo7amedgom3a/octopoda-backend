# Evidence normalizers

> **Status: scaffold.** `checkov.py`, `trivy.py`, `tflint.py`, `opa.py` and `infracost.py` are
> empty files. `__init__.py` is a one-line docstring. This README defines the normalization
> contract.

Normalizers convert raw scanner/cost output into the **stable evidence schema** owned by the
`evidence` module. They are deterministic, versioned, and tested against golden outputs.

## Contract

Each normalizer exposes a pure function (no I/O, no logging of secrets):

```python
def normalize(
    raw: bytes | dict,
    *,
    run: RunContext,
    source_version: str,
    source_map: SourceMap,
) -> NormalizedResult: ...
```

`NormalizedResult` contains:

```python
@dataclass(frozen=True, slots=True)
class NormalizedResult:
    findings: list[FindingDraft]
    evidence: list[EvidenceDraft]
    cost: CostEstimateDraft | None
    warnings: list[str]
    stats: dict[str, int]
```

A `FindingDraft` must fill:

| Field | Rule |
| --- | --- |
| `rule_id` | Tool rule ID (`CKV_AWS_145`, `AVD-AWS-...`, `OCTO_*`); stable |
| `tool` | `checkov`, `trivy`, `tflint`, `opa`, `octopoda` |
| `source_version` | Tool version from the run, not guessed |
| `severity` | Normalized enum (`critical/high/medium/low/info`) |
| `title` | Short, user-facing |
| `message` | Detail, no secrets |
| `target_refs` | Component/edge IDs resolved through the source map; can be empty → architecture-level |
| `frameworks` | e.g. `CIS`, `SOC2`, `SAMA`, `NCA` when the tool provides them |
| `payload` | Safe normalized fields (file/line/address/resource) |
| `observed_at` | Run timestamp (UTC) |
| `idempotency_key` | `(tool, rule, target, file/line, run or source version)` per rules below |

Normalizers must not:

- call the network/LLM,
- persist anything,
- invent target IDs,
- drop unknown findings silently,
- include secrets/raw plan values in `payload`.

## Target mapping

Resolve findings to graph targets using, in order:

1. **Source map:** Terraform address → component ID (`aws_s3_bucket.invoices` → `cmp_…`).
2. **File/line:** file + line → address → component.
3. **Resource address in the payload** (Trivy/Checkov often include it).
4. **Unmapped:** keep the finding at architecture/version level and add a `mapping` warning.

Rules:

- Never guess a component by fuzzy name matching.
- If a resource maps to multiple components (rare), emit one finding per target with a shared
  idempotency base or target the architecture with refs.
- Evidence for a deleted component is retained and marked `orphaned`.

## Per-tool mapping

### Checkov

- Input: JSON report (`--output json`) or SARIF.
- Rule ID: `check_id` (`CKV_AWS_*`).
- Severity: `severity` (may be missing → default `medium`, record a warning).
- Resource: `resource` (Terraform address) → source map.
- File/line: `file_path`, `file_line_range[0]`.
- Frameworks: map Checkov guideline/framework fields if present.
- Fix: keep the tool’s guidance in `payload`, not as auto-apply text.

### Trivy

- Input: JSON (`--format json`), config/misconfig or vulnerability results.
- Rule ID: `AVD-*` / vulnerability ID (`CVE-*`); namespace it (`trivy:CVE-...`) if needed.
- Severity: `CRITICAL/HIGH/MEDIUM/LOW/UNKNOWN` → `info` for unknown.
- Target: resource address or file path; for OS packages without an IaC target → architecture
  level (usually not relevant to an IaC plan).
- Keep package/version in `payload`; never secrets.

### TFLint

- Input: JSON (`--format json`).
- Rule: `rule.name` / `rule.id`.
- Severity: `ERROR` → `high`, `WARNING` → `medium`, `NOTICE` → `low` (configurable mapping table).
- Target: `range.filename` + `range.start.line` → source map.
- Lint-only issues still map to a component when possible.

### OPA / Conftest

- Input: JSON output of `conftest test --output json` / policy results.
- Rule: policy package/rule (`OCTO_NET_01`, `OCTO_IAM_03`).
- Severity: policy metadata (`deny` → high by default; `warn` → medium); allow per-policy
  severity.
- Target: the resource/address in the message or the input path; fall back to architecture.
- Keep the policy code/version; no policy source secrets.

### Infracost

- Input: JSON (`infracost breakdown --format json`).
- Not a finding; produce a `CostEstimateDraft`:
  - total + currency,
  - per-resource line (`name`, `resourceType`, `monthlyCost`),
  - assumptions (usage inputs, region),
  - unallocated cost if a line cannot map to a component.
- Map resource addresses via the source map; unmatched lines stay unallocated but visible.
- Never present an estimate as a bill; mark `basis: estimate`.

## Severity mapping (single table)

| Native | Normalized |
| --- | --- |
| `CRITICAL` | `critical` |
| `HIGH` / `ERROR` (TFLint) | `high` |
| `MEDIUM` / `WARNING` | `medium` |
| `LOW` / `NOTICE` | `low` |
| `UNKNOWN` / missing | `info` + warning |
| OPA `deny` | `high` (or policy override) |
| OPA `warn` | `medium` |

Keep this table in code/tests; if a tool changes its labels, add a mapping and a golden test.

## Idempotency and dedupe

- A run + tool + rule + target + location yields one finding.
- Re-normalizing the same raw output must produce byte-identical normalized records (stable
  ordering).
- Re-running a scan creates a **new run** and new evidence; old evidence remains, display
  supersedes.
- Duplicate tool output lines (same rule/target) dedupe with a warning count, not silent drop.
- Persist the normalizer version; a change that alters output requires a new version and updated
  goldens.

## Error handling

| Case | Behaviour |
| --- | --- |
| Malformed/empty JSON | Run step fails with a clear diagnostic; keep other tools’ evidence |
| Unknown severity | Map to `info`, warning |
| Unknown resource/address | Architecture-level finding + `mapping` warning |
| Partial tool output | Normalize what is valid; record warnings; never drop valid findings |
| Tool version missing | Fail the step (evidence must be attributable) |
| Oversized output | Truncate payloads with a marker; store raw artifact in S3 if needed |

No normalizer may raise on a single bad record; collect and report.

## Testing

- Golden inputs/outputs per tool version under fixtures.
- Severity mapping and missing fields.
- Target mapping: address, file/line, unmapped, multi-target, deleted/orphan.
- Idempotency: same input → identical output; duplicate lines dedupe.
- Cost math: cents/currency, per-resource + unallocated = total, assumptions.
- No secrets in normalized payloads (fixture with fake keys/account IDs).
- Deterministic ordering and stable IDs.
- Schema validation: every output matches the evidence DTO.

## Open questions / next steps

1. **Source map ownership:** import-time table vs version snapshot mapping; normalizers need a
   stable map.
2. **SARIF as the primary input** for Checkov/Trivy vs native JSON; SARIF may simplify but loses
   some fields.
3. **Tool version pinning:** which versions are supported; store in run metadata.
4. **Framework mapping:** CIS/SOC2/SAMA/NCA tags may require a rule metadata table.
5. **Fix templates:** normalizers may pass a structured fix reference; validation/apply belongs
   to warehouse.
6. **Cost units:** some providers report hourly/monthly; normalize to monthly cents with
   explicit assumptions.
7. **Large output:** artifact storage vs truncated payload; decide thresholds.

## Related

- [Evidence module](../../README.md)
- [Terraform importer/source map](../../../terraform/README.md)
- [Modules index](../../../README.md)
- [Sync contracts §3.5](../../../../../../docs/product_context/08-architecture-sync-contracts.md#35-evidence)
- [PRD EV-1…EV-4](../../../../../../docs/product_context/06-prd-v3.md)
