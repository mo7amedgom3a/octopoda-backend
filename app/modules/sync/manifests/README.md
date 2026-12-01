# Adapter manifests

> **Status: implemented (1 Dec 2026).** One YAML per `SyncComponent`; loaded strictly
> (`extra="forbid"`, file name = component, write mode allowed for the direction, `writableFields`
> for direct/propose). Registered into `sync.adapter_manifests` on first use. `enabled: false` hides
> an adapter and rejects its attempts. `expectedIntervalSeconds: null` = on demand.

Every integration that reads or writes the warehouse declares a **manifest** here. The manifest
is the machine-readable contract used by the registry, Sync Health, conflict policy and contract
tests. A component without a manifest (and a row in the component matrix) cannot be enabled.

## Manifest shape

```yaml
component: terraform-import
displayName: Terraform import
direction: inbound                      # inbound | outbound | bidirectional
contractVersion: 1.0.0                  # manifest/contract semver
schemaVersion: 1.0.0                    # payload schema semver
description: Import plan.json into a change-set proposal.
triggers:
  - manual.upload
  - ci.plan.upload
capabilities:
  - import.plan_json
  - propose.components
  - propose.edges
writeMode: propose                      # direct | propose | append | render
authority: terraform                    # user | terraform | cloud | derived | evidence
writableFields:
  - /config/overrides/**
  - /sourceRefs/**
conflictPolicy: propose_only            # propose_only | auto_apply_if_clean | append_only | lww
idempotency: header:X-Octopoda-Idempotency-Key
healthCheck: /v1/adapters/terraform-import/health
expectedIntervalSeconds: 300
evidenceTypes:
  - plan_summary
failureBehavior: retry_then_quarantine # retry_then_quarantine | retry_then_skip | quarantine | reject
owner: backend
```

## Fields

| Field | Required | Rule |
| --- | --- | --- |
| `component` | yes | Stable adapter ID (`terraform-import`, `checkov`, `github`, `dsl`, …); unique |
| `displayName` | yes | UI label |
| `direction` | yes | `inbound`, `outbound`, `bidirectional` |
| `contractVersion` | yes | Semver; breaking changes increment major |
| `schemaVersion` | yes | Semver of the payload/evidence schema |
| `description` | no | Short purpose |
| `triggers` | yes | Allowed triggers (`manual.upload`, `ci.plan.upload`, `webhook.push`, `schedule`, …) |
| `capabilities` | yes | Machine-readable operations (`import.plan_json`, `scan.checkov`, …) |
| `writeMode` | yes | `direct`, `propose`, `append`, `render` (product matrix) |
| `authority` | yes | Primary field authority |
| `writableFields` | conditional | JSON Pointer patterns; required for `direct`/`propose` |
| `conflictPolicy` | yes | `propose_only`, `auto_apply_if_clean`, `append_only`, `lww` |
| `idempotency` | yes | e.g. `header:X-Octopoda-Idempotency-Key` |
| `healthCheck` | yes | Path or identifier to report health |
| `expectedIntervalSeconds` | yes | Used for lag/stale thresholds (2×/3×) |
| `evidenceTypes` | no | Evidence records this adapter appends |
| `failureBehavior` | yes | Retry/quarantine/reject |
| `owner` | no | Team/role for alerts |
| `secrets` | no | **References only**, never values |

Global rules:

- A manifest must correspond to a row in [08 §9 component matrix](../../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix).
- A `propose` adapter may only write within its `writableFields`; authority still applies (a
  `user` field wins until accepted).
- `append_only` means evidence only; it must not propose graph changes.
- `lww` is layout-only; no other adapter may use it.
- `render` adapters never write to the warehouse.
- Secrets are references (secret-manager keys), never literals.
- Manifest versions are immutable; a change creates a new version and is reviewed.

## Adapters in the MVP

| Component | Direction | Write mode | Authority | Conflict policy |
| --- | --- | --- | --- | --- |
| `dsl` | bidirectional | direct | user | rebase/reject |
| `canvas` (read) | outbound | render | — | — |
| `canvas` (edit, P1) | bidirectional | direct | user (semantics), lww (layout) | rebase; LWW layout |
| `terraform-import` | inbound | propose | terraform | propose_only |
| `terraform-export` | outbound | render | — | — |
| `github-ci` | bidirectional | propose + render | terraform/evidence | propose_only |
| `checkov` | inbound | append | evidence | append_only |
| `trivy` | inbound | append | evidence | append_only |
| `tflint` | inbound | append | evidence | append_only |
| `opa` | inbound | append | evidence | append_only |
| `cost` | inbound | append | evidence | append_only |
| `mcp` | inbound | propose | user (on approval) | propose_only |
| `octopoda-agent` | inbound | propose | user (on approval) | propose_only |
| `reports` | outbound | render | — | — |
| `templates` (P1) | inbound | propose | user | propose_only |

Post-MVP: cloud discovery, drift, proof lab, CloudFormation, GitLab, Slack, CLI/IDE. Do not
enable an adapter without a manifest, matrix row and contract test.

## Registration lifecycle

```
draft manifest → validate → contract tests → review → active (per environment)
                                     ↘ rejected/deprecated
```

Rules:

- Validation is automatic at startup/CI: required fields, semver, allowed write mode/direction,
  matrix row, writable-field syntax, health path.
- An adapter is enabled per org/project (`adapter_registrations`); the manifest is global.
- Disabling stops ingestion; it does not delete data.
- Deprecation: keep the manifest for at least one minor release; mark deprecated; migrate
  configs; remove in the next major.
- Contract tests are part of CI; a failing manifest blocks release.

## Contract tests

For each manifest:

1. Required fields/types/semver parse.
2. Direction + write mode + conflict policy combination is allowed.
3. Component matrix row exists; capabilities are recognized.
4. Writable fields are valid JSON Pointer patterns and within the adapter's authority.
5. Idempotency/health/failure fields are actionable.
6. Golden payload → expected normalized result/change set/evidence.
7. Duplicate/replay behavior; quarantine behavior.
8. No secrets/literals in the manifest.

## Health semantics

- `expectedIntervalSeconds` defines the freshness window:
  - `degraded` when lag > 2×,
  - `stale` when no success within 3×.
- A manifest without a health check cannot be enabled.
- Some adapters are push-only; they report attempts instead of being polled.

## Testing and review checklist

- [ ] Manifest validates and maps to a component-matrix row.
- [ ] Direction/write mode/authority/conflict policy are consistent.
- [ ] Writable fields are least-privilege.
- [ ] Idempotency and failure behavior are explicit.
- [ ] No secret values; references only.
- [ ] Health interval and alert owner are set.
- [ ] Golden/contract tests exist.
- [ ] README/module docs link the manifest.

## Open questions / next steps

1. **Manifest storage:** files here vs DB table/registry. Files are reviewable; DB is dynamic.
   A sync job can load files into the registry.
2. **Schema versioning:** how payload schemas are validated at ingestion (JSON Schema per
   adapter?).
3. **Capabilities vocabulary:** freeze a list; unknown capabilities fail registration.
4. **Per-environment enablement:** manifest global, registration per env/org; confirm.
5. **Secret references:** choose the platform secret-store reference format.
6. **Retry defaults:** per manifest vs global; keep explicit.
7. **Adapter ownership:** add CODEOWNERS per manifest folder when the team grows.

## Related

- [Sync module](../README.md)
- [Component matrix](../../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix)
- [Adapter contract](../../../../../docs/product_context/08-architecture-sync-contracts.md#5-adapter-contract)
- [Modules index](../../README.md)
- [Backend architecture](../../../../docs/architecture.md)
