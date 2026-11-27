# Terraform HCL templates

> **Status: scaffold.** This folder contains only `.gitkeep`. No template is implemented. This
> README defines the template contract; the [`terraform` module](../README.md) owns the
> exporter.

Templates render a component’s **effective configuration** into deterministic Terraform/OpenTofu
HCL. They are data-driven, not AI-generated, and must validate.

## Contents (planned)

```
templates/
└── aws/
    ├── vpc.tf.tmpl
    ├── subnet.tf.tmpl
    ├── security_group.tf.tmpl
    ├── lb.tf.tmpl
    ├── lambda_function.tf.tmpl
    ├── s3_bucket.tf.tmpl
    ├── sqs_queue.tf.tmpl
    └── db_instance.tf.tmpl
```

Companion templates (IAM role/policy, log group, route table, etc.) live beside these when
implemented. The catalog definition references the template path.

## Template contract

Example (`aws/lambda_function.tf.tmpl`):

```hcl
# octopoda: component={{ component.id }} kind={{ component.kind }} version={{ version.id }}
resource "aws_lambda_function" "{{ handle }}" {
  function_name = "{{ name }}"
  role          = {{ ref .companions.role.arn }}
  runtime       = "{{ config.runtime }}"
  memory_size   = {{ config.memoryMb }}
  timeout       = {{ config.timeoutSec }}

  environment {
    variables = {
{{#each config.environment}}
      {{ @key }} = "{{ this }}"
{{/each}}
    }
  }

  tags = {
    octopoda:managed = "true"
    octopoda:version = "{{ version.number }}"
  }
}
```

Rules:

- **Deterministic:** same effective config + template version + catalog version → byte-identical
  output.
- **Effective config only:** defaults + overrides + injected; never raw overrides alone.
- **No missing required fields:** validate against the catalog schema before rendering.
- **Escaping:** HCL string escaping for quotes/backslashes/newlines; never inject raw user text
  into a resource name/address.
- **References:** use Terraform references/expressions, not hardcoded ARNs where a reference is
  possible; injected values from companions/edges are explicit.
- **Only non-default values:** do not emit every catalog default; omit defaults unless required
  for validity/readability.
- **Provider/version blocks:** emitted once by the module assembler, not per resource.
- **Tags:** include `octopoda:*` provenance tags consistently; do not overwrite user tags.
- **Secrets:** never render secret values; use `var`/`data`/secret-manager references.
- **No `provisioner`, `local-exec`, remote-exec or `null_resource`** in generated code.
- **No module-level `terraform apply`/backend config**; backend is the customer’s choice.
- **Comments:** a provenance header per resource/file; comments must not contain customer
  secrets.

## Template inputs (target)

| Input | Meaning |
| --- | --- |
| `component.id` / `handle` / `name` / `kind` / `kindVersion` | Stable identity |
| `config.*` | Effective config (schema-validated) |
| `ref.*` | References to other components/attributes (ARN, ID, name) |
| `companions.*` | Owned companion references (IAM role/log group/SG) |
| `version.*` | Version ID/number/hash for provenance |
| `provider.region` / `env` | Provider/region/environment metadata |
| `tags.*` | Merged user/org tags |

The renderer provides these; templates must not read global state or call functions with side
effects.

## Output assembly

The exporter (not templates) is responsible for:

1. Loading the version snapshot and catalog definitions.
2. Computing effective config and resolved refs.
3. Topologically ordering resources (parents/references first, then address).
4. Rendering each template and assembling files (`main.tf`, `variables.tf`, `outputs.tf`,
   `versions.tf`, per-resource files as decided).
5. Adding `moved` blocks for renames.
6. Formatting (`terraform fmt`) and validating (`init -backend=false`, `validate`) in the
   sandbox/CI.
7. Writing the artifact and provenance manifest.

Templates must be pure functions of their inputs; the exporter owns ordering and assembly.

## Determinism and validation

- Canonical JSON/ordering for maps; stable file/header order.
- No timestamps, random IDs or environment-dependent values in generated HCL (except explicit
  version tags).
- Run `terraform fmt` before hashing? Decide: format then snapshot the formatted bytes; the
  artifact should be reproducible.
- Validate against the pinned provider version in CI. Generated HCL that does not validate fails
  the export/job and CI.
- Golden snapshots per kind/connection; review diffs.
- `moved` blocks must not accidentally move unrelated resources.

## Testing

- Template render tests with fixture components/effective config.
- Golden HCL snapshots per kind (and companion sets).
- Empty/minimal config and full config.
- Special characters in names/tags/environment (escaping).
- Missing required field → validation error, no partial output.
- Reference resolution (ARNs/IDs) and dependency ordering.
- `moved` blocks for rename scenarios.
- `fmt`/`validate` in CI for every generated fixture.
- Determinism: render twice → identical bytes.
- No secrets in generated output (fixture with fake secrets).

## Open questions / next steps

1. **Template engine:** Go templates, Jinja2, or a pure Python renderer. Pick one with strict
   escaping and deterministic output; keep it sandboxed.
2. **File layout:** one file per resource vs one per kind/module. Product examples use modules;
   decide for readability and diff quality.
3. **Provider version pinning:** generated `versions.tf` vs customer-managed. Likely emit
   compatible constraints, not hard pins.
4. **`moved` block source:** requires a handle/address history; define rename detection before
   emitting.
5. **Tag policy:** which tags are mandatory (`octopoda:managed`, version, project) and how user
   tags merge.
6. **Secrets references:** standardize `data "aws_secretsmanager_secret"` patterns or variables;
   never literal secrets.
7. **Multi-cloud:** template folder per provider; do not mix provider assumptions.
8. **Terraform vs OpenTofu:** syntax is compatible; validation harness uses OpenTofu; document
   any divergence.

## Related

- [Terraform module](../README.md)
- [Catalog definitions](../../catalog/definitions/README.md)
- [Modules index](../../README.md)
- [PRD IM-3/IM-4](../../../../../docs/product_context/06-prd-v3.md)
- [Sync contracts §9](../../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix)
