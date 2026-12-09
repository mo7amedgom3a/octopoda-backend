---
name: octo-to-terraform
description: How an Octopoda architecture graph becomes Terraform, and how to write the TerraformGenerationSpec that shapes it (variables, outputs, tags, backend, environments, tests). Use whenever planning, reviewing or repairing the Terraform generated from an architecture.
metadata:
  lifecycle-status: active
  domain: iac-generation
---

# Octopoda graph → Terraform

You do **not** write Terraform resources. Octopoda's exporter renders every resource from the
architecture graph, deterministically. You write a **generation spec** that decides how that
Terraform is parameterised and packaged, so the result follows `terraform-style-guide`. Load that
skill too; this one tells you what the exporter already does and what the spec can change.

## What the exporter already does (do not repeat it in the spec)

- **One resource per component.** The resource label is the component handle in snake_case
  (`orders-db` → `aws_db_instance.orders_db`). Renames emit `moved` blocks automatically.
- **Module tree.** Resources are grouped into one child module per domain under `modules/<domain>/`:
  `network, security, data, messaging, compute, ai, edge, observability, core`. The root
  `main.tf` calls them in that order and wires every reference that crosses a module boundary
  (output in the owner, variable in the consumer). Change a grouping only with `module_overrides`,
  and follow `refactor-module` when you do.
- **References are injected.** Parents (`subnet_id`, `vpc_id`), companions (a Lambda's `role` from
  its `iam-role`, its log group), security groups and graph edges (`reads_writes`, `triggers`, …)
  become Terraform references. Never bind those attributes to a variable.
- **Secrets are variables already.** Redacted attributes become `sensitive = true` string
  variables. Do not declare them again; you may give them a better description.
- **Tags.** Every taggable resource gets `octopoda:managed = "true"` and `octopoda:component`. Your
  `common_tags` are added on top through the provider's `default_tags`.
- **Root outputs.** Entry points (API endpoint, CloudFront domain, LB DNS name, bucket, queue URL,
  topic ARN, table, database address, function name) are already output. Add outputs only for
  values a consumer of the module needs and that are not in that list.

## The spec

```json
{
  "versions": {"terraform": "~> 1.9", "aws": "~> 6.36"},
  "backend": {"type": "s3", "bucket": "acme-tfstate", "key": "orders/terraform.tfstate",
              "region": "us-east-1", "use_lockfile": true},
  "locals": {"common_tags": {"Project": "orders", "ManagedBy": "Terraform"}},
  "variables": [
    {"name": "db_instance_class", "type": "string", "description": "RDS instance class of the orders database",
     "default": "db.t3.medium", "sensitive": false,
     "validation": [{"condition": "can(regex(\"^db\\\\.\", var.db_instance_class))",
                     "error_message": "Must be an RDS instance class such as db.t3.medium."}],
     "binds": [{"component": "orders-db", "attr": "instance_class"}]}
  ],
  "outputs": [
    {"name": "orders_queue_arn", "description": "ARN of the orders queue", "component": "orders-queue",
     "attr": "arn", "sensitive": false}
  ],
  "module_overrides": {},
  "environments": [{"name": "dev", "tfvars": {"db_instance_class": "db.t3.micro"}},
                   {"name": "prod", "tfvars": {"db_instance_class": "db.r6g.large"}}],
  "tests": [{"name": "defaults", "content": "mock_provider \"aws\" {}\n\nrun \"plan_defaults\" { ... }"}],
  "readme": "# Orders infrastructure\n..."
}
```

Field rules:

1. **variables** lift literal attribute values into `var.<name>`. Bind a value that differs between
   environments or that an operator tunes: sizes, counts, instance classes, retention, capacity,
   CIDRs, feature toggles (see [variable candidates](references/variable-candidates.md)). Keep fixed
   design facts (engine, runtime, encryption algorithm) literal.
   - `name` is singular snake_case, unique, and describes the value, not the resource label.
   - `type` is a Terraform type (`string`, `number`, `bool`, `list(string)`, `map(string)`, …)
     matching the attribute's schema type. `description` is required.
   - `default` is the current value from the graph, so the module plans unchanged without tfvars.
   - Add a `validation` when the value has a known range or format.
   - One variable may bind the same attribute on several components (all Lambdas' `memory_size`)
     only when they must stay equal.
   - `sensitive: true` for anything secret; prefer not to bind secrets at all.
2. **outputs** reference `component` (handle) and `attr` (an attribute the resource exports).
   Description required; `sensitive: true` when the value is secret.
3. **locals.common_tags** use PascalCase keys (see [naming and tags](references/naming-and-tags.md)).
   Keys starting with `aws:` or `octopoda:` are reserved.
4. **backend** is `{"type": "none"}` unless the person named a state bucket. Never invent a bucket.
5. **environments** produce `env/<name>.tfvars`. Each key must be a declared variable (or `region`).
6. **tests** are `.tftest.hcl` files that use `mock_provider "aws" {}` and `command = plan`, so
   they run without credentials. Follow `terraform-test`. Assert that validations reject bad
   values (`expect_failures = [var.x]`) and that a bound variable reaches its resource. Resources
   live in child modules, so a test can only see **root outputs**: add a spec output for the
   attribute and assert on `output.<name>`. Set `region` (and any variable without a default) in
   a top-level `variables {}` block. Write the file `terraform fmt`-canonical (two-space indent,
   `=` aligned within a block): it is checked with `fmt -check`.
7. **readme** explains inputs, outputs, environments and how to run `terraform test`.

## Before you return the spec

Check it against `terraform-style-guide`'s review checklist: typed and described variables and
outputs, singular snake_case names, `~>` version constraints, no secrets in defaults, tags through
`default_tags`. The draft is then rendered and checked by `terraform fmt`, `validate`, `tflint`
and `terraform test`; when a `sandbox_diagnostics` block comes back, fix exactly what it names.
