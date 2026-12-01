# Catalog resource definitions

> **Status: implemented (28 Nov 2026).** 18 AWS kinds — the 8 MVP kinds plus the 10 companion
> kinds they create — are defined and seeded. Schemas are **generated from the Terraform AWS
> provider** (`hashicorp/aws` 6.36.0); these YAML files are the **curation overlay** on top.
> `make catalog-check` validates them offline; `make seed-catalog` upserts them (idempotent).

Adding a cloud service must be a **data** change, not a change to the canvas, DSL or every form.

## Two layers

| Layer | What | Where | Produced by |
| --- | --- | --- | --- |
| **A — generated surface** | Every Terraform attribute: name, type, required/optional/computed, sensitive, deprecated, nested blocks. Complete, never hand-edited. | `catalog/aws/<version>/<kind>.attributes.json` (committed) | `make catalog-fetch` |
| **A′ — docs snapshot** | Defaults and enums parsed from the pinned provider docs (`Defaults to`, `Valid values are`) | `catalog/aws/<version>/docs/<kind>.docs.json` (committed) | `make catalog-generate` |
| **B — curation overlay** | Placement, companions, edge rules, icons, UI hints, canonical mapping, curated defaults/enums | `app/modules/catalog/definitions/` (this folder) | hand-written |

The JSON Schema stored in `catalog.resource_schema_versions` is **built at seed time** from A + A′
+ B (`application/json_schema_builder.py` + `application/catalog_set.py`); it is not a third
committed artifact. That keeps one source of truth per field and no duplicated JSON in the repo.

## Contents

```
definitions/
├── _canonical.yaml          # cloud-neutral categories + kinds (what Octopoda is about)
└── aws/
    ├── _taxonomy.yaml       # provider, scope levels, regions, categories, services
    ├── _*.yaml excluded     # files starting with "_" are not kind definitions
    ├── vpc.yaml             # one curated overlay per kind
    ├── subnet.yaml
    ├── security_group.yaml
    ├── lb.yaml
    ├── lambda_function.yaml
    ├── s3_bucket.yaml
    ├── sqs_queue.yaml
    ├── db_instance.yaml
    └── <10 companion kinds>.yaml
```

`catalog/aws/kinds.yaml` is the other half of the contract: it lists **which** Terraform types to
extract and their `role` (`primary` | `helper` | `attachment` | `policy`). A kind must appear in
both places — the validator fails if they disagree.

## Definition shape

```yaml
apiVersion: octopoda.io/v1alpha1
kind: ResourceDefinition

metadata:
  name: aws_lambda_function      # canonical kind ID = Terraform type (decision D1)
  version: 1                     # bump on a semantic change (type/enum/required field)
  provider: aws
  service: lambda                # must exist in _taxonomy.yaml
  canonicalKind: serverless_function   # cloud-neutral kind from _canonical.yaml
  displayName: Lambda function
  description: Event-driven function with its execution role and log group.
  icon: aws/resource/aws-lambda/lambda-function   # key in catalog.icons, never a URL
  scopeLevel: region             # global | account | region | zone

placement:
  container: false               # can it hold children? (VPC/subnet true)
  allowedParents:
    - {kind: aws_subnet, via: vpc_config.subnet_ids}   # `via` is an attribute of THIS kind

ui:
  shape: node                    # container | node | hybrid (defaults from `container`)
  defaultSize: {width: 220, height: 76}
  color: {background: "#FF9900", border: "#CC7A00"}
  # Optional geometry hints consumed by ui_schema's resolver:
  layout: {margin: 24, padding: 24}
  fieldOrder: [runtime, handler, memory_size, timeout]
  fields:
    runtime: {label: Runtime, widget: select}
    memory_size: {label: Memory (MB), widget: number, step: 64}

schema:                          # overlay on the generated schema
  defaults: {memory_size: 512, timeout: 30}          # curated wins over parsed docs
  enums: {runtime: [python3.13, python3.12, nodejs22.x]}
  extra:                         # Octopoda-only fields, marked x-octopoda.synthetic
    tier: {type: string, enum: [public, private], default: private}
  require: [subnet_id]           # promote an optional provider attribute to required

companions:
  - {kind: aws_iam_role, handle: "{{handle}}_role", required: true, hidden: true}
  - {kind: aws_cloudwatch_log_group, handle: "{{handle}}_logs", required: true, hidden: true}

connections:
  outbound:
    - to: aws_s3_bucket          # a concrete kind; its canonical kind keys the rule
      intents: [reads_from, writes_to, reads_writes]
      iam:
        writes_to: [s3:PutObject]
        reads_from: [s3:GetObject]
      compiles: [iam_statement, env_ref]
  inbound:
    - from: aws_sqs_queue
      intents: [triggers]
      compiles: [event_source_mapping]

terraform:
  resource: aws_lambda_function  # must equal metadata.name (D1)
  template: templates/aws/lambda_function.tf.tmpl
  importFrom: [aws_lambda_function]

replaceOn: [function_name, package_type]   # best-effort ForceNew; the provider schema omits it
```

## Field rules

| Field | Required | Rule |
| --- | --- | --- |
| `metadata.name` | yes | `aws_*` Terraform type; unique; must equal `terraform.resource` |
| `metadata.version` | yes (default 1) | Monotonic; bump when the authoring contract changes |
| `metadata.service` | yes | Slug from `_taxonomy.yaml` |
| `metadata.canonicalKind` | yes | Id from `_canonical.yaml` |
| `metadata.icon` | yes | Key that exists in `catalog.icons` (seed aborts otherwise) |
| `metadata.scopeLevel` | yes | Must be a declared scope level |
| `placement.allowedParents[].via` | when a parent is declared | An attribute path of **this** kind |
| `schema.extra` | no | Must not shadow a generated property; must declare `type` |
| `schema.require` | no | Must be an existing property |
| `companions[].kind` | yes | Must be a defined kind (companions are real kinds, not synthetic) |
| `connections[].to/from` | yes | Must be a defined kind; `intents` from `app/shared/vocabulary.py::Intent` |
| `replaceOn` | no | Attribute paths; drives `resource_attributes.forces_replacement` |

Precedence for defaults and enums: **curated YAML > parsed provider docs**. Curated defaults are
validated against the property schema at seed time.

## Icons

Definitions store an icon **key** (`aws/resource/aws-lambda/lambda-function`). Icons are uploaded
to the R2 bucket `octopoda-catalog-assets` (public through its `r2.dev` URL) and registered in
`catalog.icons` by `make sync-icons`. The API builds
`<ASSETS_CDN_BASE_URL>/<object key>` at request time, so changing the CDN host never needs a data
migration. Fallback chain: `ui_hints.icon` → `services.icon_key` → `canonical_kinds.icon_key`.

Curation helper: `make catalog-icons q=lambda` lists candidate keys from the database.

Reality checks worth remembering: the icon package has **no** security-group or target-group icon,
so `aws_security_group` uses the NACL icon as a documented stand-in and the ELB companions use the
service icon; VPC route tables use `aws/resource/amazon-vpc/router`.

## Commands

```bash
make catalog-fetch      # network: terraform init + providers schema -json, trimmed + committed
make catalog-generate   # network (docs) or `-- --reuse`: defaults/enums snapshots + validation
make catalog-check      # offline, no DB: definitions vs generated surface, cross-references
make seed-catalog       # offline, DB: idempotent upsert; fails before writing on any error
```

`make catalog-check` is the CI gate; `make seed-catalog` is a runbook step after `make migrate`.

## Validation (all blocking, before any write)

1. Every kind in `catalog/aws/kinds.yaml` has both a definition and a generated attribute file.
2. `metadata.name == terraform.resource`; provider matches the folder.
3. Service, canonical kind and scope level exist in the taxonomy.
4. Icon key is non-empty and exists in `catalog.icons` (database check at seed time).
5. Every `allowedParents`, `companions[].kind` and `connections[].to/from` resolves to a kind.
6. Every `via` and `replaceOn` path exists in the child's attribute surface.
7. Every UI field, default, enum, extra and required overlay names a real schema property.
8. Every default validates against its property schema (JSON Schema 2020-12).
9. Generated attribute files are current (`make catalog-fetch -- --check` in CI when the cache exists).
10. Seeding twice changes no row and no id.

## Adding a kind

1. Add the Terraform type to `catalog/aws/kinds.yaml` with its `role`.
2. `make catalog-fetch` (downloads nothing new if the provider is cached) → attribute file.
3. `make catalog-generate -- --reuse` → docs snapshot for the new kind.
4. Write `definitions/aws/<stem>.yaml`: metadata, placement, ui, schema overlay, companions,
   connections, terraform, `replaceOn`. Pick the icon with `make catalog-icons q=<service>`.
5. `make catalog-check` → `make seed-catalog` → `curl /v1/catalog/kinds/<type_key>`.

## Known limitations (deliberate for the MVP)

- **`forces_replacement` is curated.** The provider schema does not expose `ForceNew`; `replaceOn`
  carries the fields we care about. CloudFormation `createOnlyProperties` is a possible enrichment.
- **Docs parsing is best-effort.** Only defaults and scalar enums are extracted, top-level only;
  curated YAML always wins. Nested defaults are not parsed.
- **No `cost`/`policy` sections.** Pricing lives in the `cost` module (its own rate cards and
  `cost.skus`, keyed by the same Terraform type keys); `policy_rules` belong to the evidence work.
- **`schema.extra` is for genuine product fields** (`subnet.tier`). Every synthetic property is
  marked `x-octopoda: {synthetic: true}` and must be excluded by import/export.

## Related

- [Catalog module](../README.md)
- [Terraform templates](../../terraform/templates/README.md)
- [Modules index](../../README.md)
- [Data layer / catalog](../../../../../docs/product_context/data-layer.md)
