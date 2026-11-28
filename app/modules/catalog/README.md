# `catalog` module

> **Status: kinds implemented (28 Nov 2026).** 18 AWS kinds (8 MVP + 10 companions) are defined
> under [`definitions/`](definitions/), generated from the **Terraform AWS provider schema**
> (`hashicorp/aws` 6.36.0), validated and seeded with `make seed-catalog`. `CatalogPort`,
> `GET /v1/catalog/kinds` and `GET /v1/catalog/kinds/{typeKey}` are live. Icons were already
> implemented. What remains is the DSL/warehouse consumers and non-AWS providers.

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers exist; see [Data ownership](#data-ownership). Repositories,
> services and routes are still stubs.

Owns **resource kinds as data**: what a VPC/Lambda/RDS/S3/SQS/ALB/security group/subnet *is*,
which configuration fields it accepts, where it may live, what it may connect to, and which
companion resources it requires. The catalog is the shared contract for the DSL, Terraform
import/export, the inspector form, validation, agents and MCP.

## Why it exists

Octopoda should add a cloud service by adding a **definition**, not by changing the canvas,
the DSL parser and every form. The catalog is the single place where resource semantics live:

- the frontend renders inspector forms from `configSchema` + UI hints;
- the DSL validates kinds, defaults, parents and connection intents;
- the importer maps Terraform resources to canonical kinds;
- the exporter renders provider resources from effective config;
- agents get a machine-readable catalog instead of hallucinating fields;
- policy/cost tools attach rule/cost metadata by kind.

See [high-level §7](../../../../docs/product_context/high-level.md) and
[data-layer](../../../../docs/product_context/data-layer.md).

## Responsibilities

- Load and validate **versioned `ResourceDefinition`** documents.
- Provide **canonical kind metadata**: ID, provider, category, icon, container flag, lifecycle.
- Provide **config JSON Schema**, defaults, required fields and UI hints.
- Enforce **placement**: allowed parents, preferred parent, singleton/root rules.
- Provide **companion rules** (e.g. Lambda → IAM role, log group, security group).
- Provide **connection rules** (allowed source/target kinds, intents, IAM actions, injected
  resources) and edge defaults.
- Map canonical kinds ↔ Terraform/OpenTofu resource types (and later other providers).
- Expose a stable `CatalogPort`/facade for other modules and a read-only HTTP API.
- Support `generic` for unknown imported resources with a classification prompt.
- Version definitions so existing graphs can be validated/migrated against the version they
  were written with.

## Boundaries (what it does not do)

- **Does not store architecture instances, components or edges.** It describes kinds; the
  warehouse owns instances.
- **Does not write or validate a specific architecture graph.** It validates a *component
  spec* or an *edge spec* passed by the warehouse; graph invariants (cycles, revisions,
  authority) are warehouse rules.
- **Does not render HCL.** The catalog may hold template references/metadata; rendering is
  `terraform`.
- **Does not run scanners, cost tools or policies.** It holds rule/cost metadata references;
  `evidence` executes tools.
- **Does not own UI layout or styling.** It supplies form hints; `ui_schema` builds view models.
- **Does not fetch live cloud prices or schemas at request time.** Definitions are versioned,
  loaded data; refresh is an offline/admin process.
- **Does not accept customer-specific kinds** in the MVP (custom org kinds are later).

## MVP kinds

The eight primary kinds (plus generated networking companions) are:

| File (planned canonical ID) | Terraform type | Category | Container | Key semantics |
| --- | --- | --- | --- | --- |
| `vpc.yaml` (`aws_vpc`) | `aws_vpc` | network | yes | CIDR, DNS, tenancy; root for subnets |
| `subnet.yaml` (`aws_subnet`) | `aws_subnet` | network | yes | Parent VPC, AZ, public/private tier |
| `security_group.yaml` (`aws_security_group`) | `aws_security_group` | network | no | Ingress/egress generated from connections |
| `lb.yaml` (`aws_lb`) | `aws_lb` | edge | no | Internet/internal, listeners; routes to compute |
| `lambda_function.yaml` (`aws_lambda_function`) | `aws_lambda_function` | compute | no | Runtime, memory, timeout, env; companions |
| `s3_bucket.yaml` (`aws_s3_bucket`) | `aws_s3_bucket` | data | no | Versioning, encryption, lifecycle, policy |
| `sqs_queue.yaml` (`aws_sqs_queue`) | `aws_sqs_queue` | integration | no | FIFO, DLQ, retention, encryption |
| `db_instance.yaml` (`aws_db_instance`) | `aws_db_instance` | data | no | Engine/version/class, Multi-AZ, subnet group, backups |

Companions (owned nodes, not separate catalog kinds in the MVP): IAM roles/policies, log groups,
security groups, route tables, internet/NAT gateways, DB subnet/parameter groups, SQS DLQ,
bucket policies. A companion is a real node with HCL/cost/findings but is owned by its parent.

> **Naming is not finalized.** Product docs use three forms: `aws_lambda_function` (PRD/08),
> `aws.lambda` (high-level), and short `lambda`/`rds` (API examples); the file stems are
> `lambda_function`/`db_instance`. This README uses the **Terraform-aligned `aws_*`** form as
> the recommended canonical ID, with aliases in the loader. Decide once (ADR D1) and never
> hardcode a different form in consumers.

## Definition format (planned)

The product defines one versioned `ResourceDefinition` per kind. The file-backed MVP should
use this shape (see also
[`definitions/README.md`](definitions/README.md)):

```yaml
apiVersion: octopoda.io/v1alpha1
kind: ResourceDefinition
metadata:
  name: aws_lambda_function        # canonical kind ID
  provider: aws
  version: 1                       # kindVersion, used by component records
  category: compute
  icon: aws/lambda
  displayName: Lambda function
placement:
  container: false
  allowedParents: [aws_subnet, aws_region]
  preferredParent: { kind: aws_subnet, where: { tier: private } }
configSchema:
  type: object
  required: [runtime]
  properties:
    runtime: { type: string, enum: [python3.12, python3.13, nodejs20.x, java21] }
    memoryMb: { type: integer, minimum: 128, maximum: 10240, default: 256 }
    timeoutSec: { type: integer, minimum: 1, maximum: 900, default: 15 }
    environment: { type: object, additionalProperties: { type: string } }
  ui:
    fieldOrder: [runtime, memoryMb, timeoutSec, environment]
companions:
  - { kind: aws_iam_role, handle: "{{handle}}_role", required: true }
  - { kind: aws_cloudwatch_log_group, handle: "{{handle}}_logs", config: { retentionDays: 30 } }
  - { kind: aws_security_group, when: "parent.kind == 'aws_subnet'" }
connections:
  outbound:
    - to: aws_s3_bucket
      intents: [reads_from, writes_to, reads_writes]
      iam:
        writes_to: [s3:PutObject]
        reads_from: [s3:GetObject]
      compiles: [iam_statement, env_ref, vpc_endpoint_suggestion]
    - to: aws_db_instance
      intents: [reads_writes]
      compiles: [security_group_ingress, secret_access, env_ref]
terraform:
  resource: aws_lambda_function
  template: templates/aws/lambda.tf.tmpl
  importFrom: [aws_lambda_function]
cost:
  infracostResource: aws_lambda_function
  usageInputs: [monthly_requests, request_duration_ms]
rules: [OCTO_LAMBDA_01_no_dlq, OCTO_LAMBDA_02_public_subnet]
```

Rules:

- The schema is the **only** source for form fields and config validation. UI hints are
  optional and must not change semantics.
- Defaults live once here; components store only **overrides**. Effective config =
  defaults ⊕ overrides ⊕ injected (computed by the warehouse/compiler).
- `allowedParents` is mandatory for a non-root kind; roots (region/account) may have `[]`.
- Companion rules are declarative; expansion is deterministic and idempotent.
- Connection rules define allowed intents and how they compile, not the instance data.
- Everything versioned; a component records the `kindVersion` it was written with.
- Unknown imported types map to `generic` and are never dropped.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Catalog read schemas | stub |
| `application/services.py` | Load/list/validate/expand use cases | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | `ResourceDefinition` etc. | implemented |
| `domain/value_objects.py` | Kind ID, schema, rules | implemented |
| `domain/repositories.py` | Definition repository port | stub |
| `ports/inbound.py` | `CatalogFacade` for other modules | stub |
| `ports/outbound.py` | Definition loader/storage port | stub |
| `infrastructure/` | YAML/DB loader, mapper | stub |
| `definitions/aws/*.yaml` | Eight MVP definitions | **empty files** |

## Public contract (target)

```python
class CatalogFacade(Protocol):
    async def list_kinds(self, provider: str | None = None) -> Sequence[KindSummary]: ...
    async def get_kind(self, kind: str, version: int | None = None) -> ResourceDefinitionDTO: ...
    async def validate_component(self, spec: ComponentSpec) -> ValidationResult: ...
    async def validate_parent(self, child: str, parent: str | None) -> ValidationResult: ...
    async def validate_edge(self, spec: EdgeSpec) -> ValidationResult: ...
    async def expand_companions(self, spec: ComponentSpec) -> Sequence[CompanionProposal]: ...
    async def effective_config(
        self, kind: str, overrides: Mapping[str, Any], injected: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...
```

`ValidationResult` contains stable issue codes and JSON-Pointer-like paths; it must never
mutate the component. The warehouse decides whether to apply.

## Use cases and business rules

1. **Load definitions** — at startup or lazily; validate the definition document itself
   (apiVersion, required fields, unique kind/version, valid JSON Schema, no dangling parent
   kinds). Fail fast on invalid definitions; never serve a half-loaded catalog.
2. **List/get kinds** — by provider/category; include schema/defaults/rules for clients and
   agents. Version-aware; default to latest.
3. **Validate component config** — required fields, types, enums, min/max, unknown keys
   (reject or preserve in `extensions` per schema). Only non-default overrides are required
   from the user.
4. **Validate placement** — parent kind must be in `allowedParents`; single parent; no
   containment cycle (cycle detection is jointly with warehouse graph rules).
5. **Expand companions** — deterministic handles, idempotent; do not duplicate existing
   companions; respect `when` predicates.
6. **Validate edge** — source/target kinds and intent allowed; actions validated against the
   target kind; normalize aliases; return a suggested alternative on failure.
7. **Effective config** — deep merge defaults + overrides + injected with schema-aware rules;
   never mutate the inputs.
8. **Map import/export** — canonical kind ↔ Terraform type; unknown maps to `generic` with a
   reason.
9. **Form metadata** — return schema + UI hints for `ui_schema`; no rendering.
10. **Versioning** — every definition has a version; component records `kindVersion`; migrations
    can upgrade old components with an explicit migration, never silently.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/catalog` | List kinds (provider/category filters) |
| `GET` | `/v1/catalog/{kind}` | One definition (schema, defaults, rules) |
| `GET` | `/v1/catalog/{kind}/versions` | Version history (P1) |
| `GET` | `/v1/catalog/providers` | Providers and status |

Read-only, no auth? Public catalog is safe, but keep it tenant-neutral and cacheable. Do not
expose internal policy templates or customer data.

## Events and workflows

The catalog is mostly static data. Planned:

| Event | When | Consumers |
| --- | --- | --- |
| `catalog.updated` | A definition version is activated | UI cache, agents/MCP, DSL, importer |

No Temporal workflows needed for loading. Offline ingestion/refresh of provider schemas is an
admin/ops job, not a request-time workflow.

## Data ownership

Icons: AWS icons live on Cloudflare R2 (`octopoda-catalog-assets`) and are registered in
`catalog.icons` / `catalog.icon_variants`; served by `GET /v1/catalog/icons`. See
[data model §4a](../../../docs/data-model.md#4a-icons-catalog-assets-on-cloudflare-r2).

Implemented in Postgres schema **`catalog`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#catalog).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `catalog.canonical_attributes` | `CanonicalAttribute` | `CanonicalAttributeRow` (PK `id`) | — |
| `catalog.canonical_categories` | `CanonicalCategory` | `CanonicalCategoryRow` (PK `id`) | — |
| `catalog.canonical_kind_attributes` | `CanonicalKindAttribute` | `CanonicalKindAttributeRow` (PK `kind_id, attribute_id`) | — |
| `catalog.canonical_kinds` | `CanonicalKind` | `CanonicalKindRow` (PK `id`) | — |
| `catalog.category_mappings` | `CategoryMapping` | `CategoryMappingRow` (PK `provider_category_id, canonical_category_id`) | — |
| `catalog.companion_rules` | `CompanionRule` | `CompanionRuleRow` (PK `id`) | — |
| `catalog.connection_implementations` | `ConnectionImplementation` | `ConnectionImplementationRow` (PK `id`) | `(connection_rule_id, provider_id, from_type_id, to_type_id)` |
| `catalog.connection_rules` | `ConnectionRule` | `ConnectionRuleRow` (PK `id`) | `(from_kind_id, to_kind_id, intent)` |
| `catalog.containment_rules` | `ContainmentRule` | `ContainmentRuleRow` (PK `parent_type_id, child_type_id`) | — |
| `catalog.icons` | `Icon` | `IconRow` (PK `id`) | `(key)` |
| `catalog.icon_variants` | `IconVariant` | `IconVariantRow` (PK `id`) | `(icon_id, size, theme)`; `(object_key)` |
| `catalog.kind_mappings` | `KindMapping` | `KindMappingRow` (PK `canonical_kind_id, resource_type_id`) | — |
| `catalog.policy_rules` | `PolicyRule` | `PolicyRuleRow` (PK `id`) | — |
| `catalog.price_dimensions` | `PriceDimension` | `PriceDimensionRow` (PK `id`) | — |
| `catalog.prices` | `Price` | `PriceRow` (PK `provider_id, sku, tier_start, effective_from`) | — |
| `catalog.provider_categories` | `ProviderCategory` | `ProviderCategoryRow` (PK `id`) | `(provider_id, slug)` |
| `catalog.providers` | `CloudProvider` | `CloudProviderRow` (PK `id`) | — |
| `catalog.region_availability` | `RegionAvailability` | `RegionAvailabilityRow` (PK `resource_type_id, region_code`) | — |
| `catalog.regions` | `Region` | `RegionRow` (PK `provider_id, code`) | — |
| `catalog.resource_attributes` | `ResourceAttribute` | `ResourceAttributeRow` (PK `resource_type_id, path`) | — |
| `catalog.resource_schema_versions` | `ResourceSchemaVersion` | `ResourceSchemaVersionRow` (PK `id`) | `(resource_type_id, source, source_version)` |
| `catalog.resource_types` | `ResourceType` | `ResourceTypeRow` (PK `id`) | `(provider_id, type_key)` |
| `catalog.scope_levels` | `ScopeLevelDef` | `ScopeLevelRow` (PK `provider_id, id`) | — |
| `catalog.services` | `Service` | `ServiceRow` (PK `id`) | `(provider_id, slug)` |

## Dependencies and collaboration

- **Consumes:** none (files/DB only).
- **Exposed to:** `warehouse` (validation/effective config), `dsl` (kinds/defaults/parents),
  `terraform` (import/export mapping), `evidence` (policy/cost metadata), `ui_schema`
  (forms), `agents`/`mcp` (tool schemas), `git_integration` (PR labels maybe).
- **Does not call:** any module. This is a leaf dependency.
- **Contract:** `CatalogFacade` in `ports/inbound.py`; consumers define matching outbound ports
  and adapters. Never expose the YAML/ORM directly.

## Invariants and security

- Unknown kinds are never dropped; they become `generic` with a classification prompt.
- Defaults are applied server-side; clients cannot smuggle hidden defaults into HCL.
- Only non-default overrides are stored/emitted by the DSL printer.
- Schema validation is server-side; the UI form is a convenience, not a trust boundary.
- Kind/version IDs are stable; changing semantics requires a new version + migration.
- A parent rule cannot be bypassed by the canvas, DSL or import; all paths validate through
  the same catalog port.
- No secrets, customer data or credentials in definitions. IAM actions are metadata, not grants.

## Testing focus

- Definition loader: valid/invalid YAML, duplicate kind/version, dangling parent, invalid
  schema, unknown keys.
- Config validation: required, types, enums, bounds, defaults, overrides-only.
- Placement: allowed/disallowed parents, root rules, cycles.
- Companion expansion: deterministic handles, idempotent, `when` predicates, no duplicates.
- Edge validation: intent matrix, actions, suggestions.
- Effective config: deep merge, injected precedence, no mutation.
- DSL/catalog round-trip for all eight kinds.
- Import mapping: every supported Terraform type maps; unknown → `generic` with a reason.
- Golden definitions: snapshot the loaded catalog for review.

## Open questions / next steps

1. **Canonical kind naming** (D1): `aws_*` vs `aws.*` vs short names. Pick one + aliases.
2. **Edge intent vocabulary** (D2): 11 named intents vs 7 API intents. Define one enum and an
   explicit API mapping.
3. **Storage** (D5): YAML now vs `catalog.*` tables. Keep the facade stable either way.
4. **Companion representation:** are companions first-class catalog kinds in the MVP, or only
   expansion templates? The eight primary kinds are clear; companions need IDs/HCL rules.
5. **Schema source:** hand-written JSON Schema vs generated from Terraform provider schemas.
   Generated is more accurate but heavier; start hand-written for 8 kinds.
6. **Definition versioning policy:** semver per kind; how migrations are applied to old graphs.
7. **Provider abstraction:** `aws` only in MVP; ensure the kind ID includes provider so
   `gcp_*`/`azure_*` can be added without reshaping the model.

## Related

- [Definitions format](definitions/README.md)
- [Modules index](../README.md) · [Warehouse](../warehouse/README.md) · [DSL](../dsl/README.md)
- [High-level authoring model](../../../../docs/product_context/high-level.md)
- [Data layer / catalog](../../../../docs/product_context/data-layer.md)
- [Backend architecture](../../../docs/architecture.md)
