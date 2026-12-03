# `octopoda` — Octopoda's own architecture

The platform architecture written in `.octo`: Lambda for the control plane and agent tools,
AgentCore for agentic hosting, Bedrock for models and retrieval, RDS for the OAG/versions, S3 for
artifacts, S3 Vectors for embeddings, and EC2 sandboxes. It is the dogfood architecture for the
backend.

## What is in it

- **Network:** one VPC, public edge for NAT, private subnets for RDS and the sandbox, route tables
  and associations.
- **Data:** RDS Postgres (Multi-AZ, 100 GB, 7-day backups, managed master password), DB subnet group
  across two AZs, parameter group, DB security group; S3 artifacts/docs; S3 Vectors bucket/index.
- **Control plane:** HTTP API → Lambda; SQS and EventBridge → worker Lambda.
- **Agent tools:** Lambda functions invoked through AgentCore Gateway.
- **AgentCore container:** runtime + endpoint, gateway + MCP target → tools Lambda, memory, browser,
  code interpreter.
- **Bedrock container:** guardrail + version, knowledge base + S3 data source, inference profile.
- **Sandbox:** one EC2 instance in a private subnet, security group, NAT egress. No ECS/Fargate.
- **Operations:** KMS key + alias, Secrets Manager secret, CloudWatch log groups, ECR image.

The AgentCore and Bedrock containers are logical groups: they hold the resources on the canvas and
in the `.octo` tree, but render no Terraform resource of their own.

## Validate it

```bash
uv run pytest -q tests/unit/test_reference_architectures.py::test_octopoda_architecture_uses_lambda_agentcore_and_rds
```

The test parses, compiles, exports and runs `terraform fmt`; when the pinned provider cache is
present it also runs `terraform init -backend=false` and `terraform validate`.

## Cost

The default cost estimate prices **infrastructure only** — RDS, EC2, NAT, S3, S3 Vectors, Lambda,
AgentCore runtime/memory, ECR, KMS, Secrets Manager and logs. Bedrock model inference is excluded
because the model and token volume change per deployment. Use the Cost page's **Include model
inference** toggle and model picker to price Claude or DeepSeek samples dynamically.
