# Catalog resource definitions

> **Status: scaffold.** The eight AWS files in `aws/` are **empty**. No loader or schema is
> implemented. This README defines the file contract; the module README defines the domain
> behavior.

Each file under `<provider>/` defines one resource kind as data. The catalog must be able to
add a cloud service by adding a definition, not by changing the canvas, DSL or every form.

## Contents

```
definitions/
└── aws/
    ├── vpc.yaml
    ├── subnet.yaml
    ├── security_group.yaml
    ├── lb.yaml
    ├── lambda_function.yaml
    ├── s3_bucket.yaml
    ├── sqs_queue.yaml
    └── db_instance.yaml
```

The file stem maps to the canonical kind. The recommended canonical ID is
`<provider>_<stem>` (e.g. `lambda_function.yaml` → `aws_lambda_function`), with aliases for the
short form (`lambda`) and dotted form (`aws.lambda`) if the product needs them. **Naming is an
open decision (D1)**; the loader must normalize aliases and consumers must never hardcode a
different form.

## Definition shape

```yaml
apiVersion: octopoda.io/v1alpha1
kind: ResourceDefinition
metadata:
  name: aws_lambda_function        # canonical kind ID
  provider: aws
  version: 1                       # kindVersion used by component records
  category: compute                # network|compute|data|integration|edge|security
  icon: aws/lambda
  displayName: Lambda function
  description: Serverless function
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
    widgets:
      runtime: select
      environment: key-value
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
  inbound:
    - from: aws_sqs_queue
      intents: [triggers]
      compiles: [event_source_mapping, iam_statement]
terraform:
  resource: aws_lambda_function
  template: templates/aws/lambda.tf.tmpl
  importFrom: [aws_lambda_function]
cost:
  infracostResource: aws_lambda_function
  usageInputs: [monthly_requests, request_duration_ms]
policy:
  rules: [OCTO_LAMBDA_01_no_dlq, OCTO_LAMBDA_02_public_subnet]
```

## Field rules

| Field | Required | Rule |
| --- | --- | --- |
| `apiVersion` | yes | `octopoda.io/v1alpha1` for now |
| `kind` | yes | `ResourceDefinition` |
| `metadata.name` | yes | Canonical kind ID, unique across definitions; stable |
| `metadata.provider` | yes | `aws` in MVP; folder must match |
| `metadata.version` | yes | Monotonic `kindVersion`; a semantic change increments |
| `metadata.category` | yes | Palette grouping; one of the canonical categories |
| `metadata.icon` | yes | Frontend asset key; no arbitrary URLs |
| `placement.container` | yes | Can it hold children? (VPC/subnet true) |
| `placement.allowedParents` | yes | Kinds allowed as parent; root kinds may be empty |
| `configSchema` | yes | Valid JSON Schema; defaults live here; UI hints optional |
| `companions` | no | Deterministic expansion; supports `when`; companion kind must exist |
| `connections` | no | Allowed intents/actions/compilation; target kinds must exist |
| `terraform` | yes | Resource type + template + import types |
| `cost` | no | Infracost mapping/usage inputs |
| `policy` | no | Rule IDs evaluated by evidence |

Global rules:

- **Defaults live once.** Components store only overrides. The printer/export never emits
  defaults.
- **Schema is authoritative.** The inspector form and server validation read it; UI hints never
  change semantics.
- **No dangling references.** Parent/companion/connection kinds must exist; the loader fails on
  a dangling kind (or records a quarantine error for an incremental catalog).
- **No secrets.** IAM actions/policy IDs are metadata; never credentials.
- **Versioning.** Changing a type/enum/required field is a semantic change → new
  `metadata.version` + migration plan for existing components.
- **Unknown fields** in a definition are rejected (or preserved under `extensions` with a
  warning) — do not silently ignore typos.
- **Stable IDs.** Renaming a kind/version is a breaking change; aliases can bridge.

## The eight MVP files

| File | Canonical ID | Terraform | Container | Companions (examples) |
| --- | --- | --- | --- | --- |
| `vpc.yaml` | `aws_vpc` | `aws_vpc` | yes | route tables, IGW/NAT, flow logs |
| `subnet.yaml` | `aws_subnet` | `aws_subnet` | yes | route table association, AZ metadata |
| `security_group.yaml` | `aws_security_group` | `aws_security_group` | no | ingress/egress rules from edges |
| `lb.yaml` | `aws_lb` | `aws_lb` | no | listeners, target groups, SG |
| `lambda_function.yaml` | `aws_lambda_function` | `aws_lambda_function` | no | IAM role, log group, SG |
| `s3_bucket.yaml` | `aws_s3_bucket` | `aws_s3_bucket` | no | policy, encryption, versioning, lifecycle |
| `sqs_queue.yaml` | `aws_sqs_queue` | `aws_sqs_queue` | no | DLQ, redrive policy, encryption |
| `db_instance.yaml` | `aws_db_instance` | `aws_db_instance` | no | subnet group, parameter group, SG, backups |

Companions are real nodes generated by expansion; they are not listed as primary kinds in the
MVP palette. Their definitions/templates still need to exist internally.

## Validation

The loader/validator should check:

1. YAML parses; required top-level fields present.
2. `metadata.name` matches the file/provider convention and is unique per version.
3. `metadata.version` is a positive integer; no duplicate `(name, version)`.
4. `configSchema` is a valid object JSON Schema; every property has a type; defaults validate
   against their schema.
5. `allowedParents` references existing kinds (or `aws_region`/`aws_account` roots).
6. Companion `kind` exists (primary or internal companion definition); handle templates are
   valid; `when` expressions are from the allowed mini-language (no arbitrary code).
7. Connection `to`/`from` kinds and intents exist in the canonical vocabulary; actions are
   non-empty when `iam` is declared.
8. `terraform.resource` exists in the mapping table; template path exists.
9. `cost`/`policy` references exist, if declared.
10. No cycles in companion expansion.

A bad definition must fail CI, not a customer request.

## Adding a kind

1. Copy the nearest definition; set canonical name/version/category/icon.
2. Define `configSchema` with defaults; keep only user-editable fields.
3. Set placement and companions.
4. Add connection rules and IAM/actions.
5. Add the Terraform resource/template/import mapping.
6. Add cost/policy references if applicable.
7. Add fixtures: valid/invalid config, parent rules, companion expansion, DSL round-trip, HCL
   snapshot, import mapping.
8. Update the module README table and the catalog API docs.
9. Version the definition; add a migration plan if existing components are affected.

## Testing

- Loader: valid file, duplicate kind/version, dangling parent/companion, invalid JSON Schema,
  missing template/resource, unknown keys.
- Schema: defaults validate; examples; required fields; enum/min/max; unknown properties.
- Placement/companions/edges: allowed/denied, deterministic/idempotent expansion.
- Terraform: resource/template/import mapping exists.
- Golden snapshots of the loaded catalog (reviewed diffs).
- DSL/print round-trip for each kind.
- HCL export snapshot for each kind + connection.

## Open questions / next steps

1. **Kind naming** (D1): canonical form and aliases; do not let file stems leak into APIs.
2. **Companion definitions:** are they full `ResourceDefinition`s or a reduced internal kind?
3. **Schema source:** hand-written for 8 kinds vs generated from provider schemas; start
   hand-written.
4. **Version migrations:** per-kind migration function vs generic JSON transform; define before
   changing v1.
5. **Template path convention:** `terraform/templates/aws/<kind>.tf.tmpl`; confirm.
6. **Policy rule ownership:** catalog references vs evidence-owned rule metadata.
7. **DB-backed catalog:** keep the loader interface so the files can move to tables.

## Related

- [Catalog module](../README.md)
- [Terraform templates](../../terraform/templates/README.md)
- [Modules index](../../README.md)
- [High-level §7](../../../../../docs/product_context/high-level.md)
- [Data layer / catalog](../../../../../docs/product_context/data-layer.md)
