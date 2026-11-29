# Terraform module scaffold

> **Status: scaffold (deliberately small).** The per-kind `.tf.tmpl` templates described in earlier
> revisions of this file were **superseded** by the schema-driven renderer in
> [`application/hcl.py`](../application/hcl.py) + [`application/exporter.py`](../application/exporter.py).

## Why there are no per-kind templates

A template lists the attributes its author thought of. The importer, however, preserves *every*
configured attribute of a resource; a template for `aws_lambda_function` that mentions six fields
would silently drop the other thirty. That breaks the round trip (IM-3/IM-4) and the "no silent
loss" invariant (I10).

The renderer instead derives a resource body from:

1. the version snapshot (what the graph stores),
2. the kind's JSON Schema (which keys are arguments, which are blocks — `x-tf-block`),
3. the graph (where a value is a reference to another component),
4. the catalog (`compiles` decides env vars, IAM statements and SG attachments).

The result is `fmt`-canonical text that is byte-identical across runs (see
`tests/unit/test_terraform_exporter.py`).

## What lives here

`templates/` is reserved for **module-level** files that are not derived from the graph:

| File | Purpose | Status |
| --- | --- | --- |
| `versions.tf` | `required_version` + `required_providers` (pinned to the catalog's provider line) | emitted by `exporter._versions_file` |
| `variables.tf` | one `variable` per redacted attribute (`sensitive = true`, no default) | emitted by `exporter._variables_file` |

If a future kind genuinely needs hand-written HCL (an exotic nested block the schema cannot
express), it should arrive as an **override hook** in the exporter with a golden test, not as a
second rendering path.

## Rules that still apply

- Deterministic output: no timestamps, no random ids, sorted maps and files, one trailing newline.
- Effective config only: only authored values are emitted; catalog defaults stay in the catalog.
- No secrets: a redacted value becomes a `var` reference.
- References over literals: parents, companions and edges render as Terraform references.
- No `provisioner`, `local-exec`, `null_resource`, backend or `provider` block in generated code.
