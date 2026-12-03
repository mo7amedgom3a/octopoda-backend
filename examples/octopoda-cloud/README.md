# `octopoda-cloud` — the platform's own cloud reference architecture

The AWS foundation Octopoda runs on, written in `.octo` and exported through the same parser,
catalog and Terraform exporter a customer uses. It is the dogfood fixture for the cloud half of
the catalog.

It contains a VPC with two public and two private subnets, an internet gateway, public and private
route tables with routes and associations, a public NAT gateway with its Elastic IP, an ALB with a
listener and target group, an ECS Fargate cluster/task/service, RDS Postgres with subnet and
parameter groups, ECR, S3, SQS, KMS plus alias, Secrets Manager and a CloudWatch log group.

## What it exercises

- Multi-AZ subnet lists. The parent subnet supplies the first value and `egress_to` edges append the
  second (`lb_subnet`, `db_subnet_group_subnet`).
- The listener's `default_action` forwards to the target group it routes to
  (`listener_target_group`).
- A public NAT gateway and its Elastic IP (`allocation_id` handle resolution).
- Set-typed nested blocks (`parameter`, `inline_policy`) render as HCL blocks, not `= [{...}]`.
- ECS task execution role policy from the `ecs-task → ecr` `reads_from` edge.
- RDS companion resources (DB subnet group, parameter group, security group).

## Validate it

The fixture is a reference test:

```bash
uv run pytest -q tests/unit/test_reference_architectures.py::test_octopoda_cloud_reference_architecture
```

The test parses the text, runs the catalog checks, compiles it against an empty graph, exports the
module and runs `terraform fmt`; when `~/.terraform.d/plugin-cache` contains the pinned AWS
provider it also runs `terraform init -backend=false` and `terraform validate`. The generated module
is written under the pytest `tmp_path`, not into the repository.

To render it by hand, use the offline harness described in `docs/` or drive the API:

```bash
POST /v1/architectures/{a}/dsl/compile   # the text -> change-set ops
POST /v1/architectures/{a}/change-sets   # accept, create a version
POST /v1/architectures/{a}/exports       # render + validate + zip
```

## Known gaps this fixture exposed

- `aws_eip` was added to the catalog for the NAT gateway's allocation.
- A second subnet is an edge, not a second parent; the DSL stays a tree. This is why the
  `egress_to` compiler kinds exist.
- The ECS task definition has only an execution role companion today. A separate application/task
  role (and `task_role_arn`) is not modelled yet, so the container's own AWS calls have no role.
- The container image is still authored in `container_definitions`; the `ecs-task → ecr` edge grants
  pull permissions but does not rewrite the image URI.
