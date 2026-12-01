# `orders-infra` — the import/export fixture

A small but realistic AWS stack used by the terraform module's tests and by the demo: VPC, four
subnets, an internet gateway, a route table, two security groups with rules, an ALB → target group →
listener → Lambda chain, RDS Postgres (multi-AZ, subnet + parameter group), S3, SQS + DLQ, an IAM
role, a log group, and two resources the catalog does **not** model (`aws_lambda_permission`,
`aws_cloudwatch_dashboard`) so the `generic` path is exercised.

`plan.json` is committed and generated **without credentials**:

```bash
terraform init -plugin-dir ~/.terraform.d/plugin-cache     # hashicorp/aws 6.36.0
terraform plan -refresh=false -out=tfplan
terraform show -json tfplan > plan.json
```

The state files and the binary plan are gitignored. Regenerate only when the stack changes, then
re-run `make test` (the import tests read the file directly).

## `orders.octo`

The canonical `.octo` text of this import (what `GET /v1/architectures/{a}/dsl` returns after the
import proposal is accepted). It is a golden file for the DSL printer: `tests/unit/test_dsl_printer.py`
fails when it drifts. After an intentional printer, importer or catalog change, regenerate it with:

```bash
uv run python -m tests.unit.dsl_factories > examples/orders-infra/orders.octo
```
