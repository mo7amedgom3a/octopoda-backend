# `octopoda-ai` — the platform's own agent reference architecture

The Bedrock + AgentCore stack Octopoda runs its agents on, written in `.octo` and exported through
the same parser, catalog and Terraform exporter a customer uses. It is the dogfood fixture for the
AI half of the catalog.

It contains an AgentCore runtime and endpoint, gateway with an MCP Lambda target, memory, browser
and code interpreter; a Bedrock agent with alias and guardrail; a knowledge base with an S3 Vectors
store, embedding model and S3 data source; an inference profile; and the supporting ECR, KMS,
secret, S3 and IAM resources.

## What it exercises

- `agentcore_artifact`: the runtime container URI comes from the ECR repository it reads from.
- `knowledge_base_storage`: the knowledge base gets an S3 Vectors storage configuration that
  references the vector index ARN, index name and vector bucket ARN.
- `kb_data_source`: the data source's S3 configuration references the bucket ARN.
- `gateway_target_lambda`: the MCP target invokes the Lambda and carries a tool schema.
- `agent_guardrail`: the agent pins the guardrail version's identifier and version.
- KMS/secret references: `customer_encryption_key_arn` and `kms_key_id` resolve to the key ARN.
- Required AgentCore `network_configuration` blocks are supplied for runtime, browser and code
  interpreter.
- Provider-specific parent attributes: `agent_runtime_id`, `gateway_identifier`, `guardrail_arn`.

## Validate it

```bash
uv run pytest -q tests/unit/test_reference_architectures.py::test_octopoda_ai_reference_architecture
```

The test does the same full path as the cloud fixture: parse, catalog checks, compile, export,
`terraform fmt`, and `terraform init -backend=false` + `terraform validate` when the pinned
provider cache is present.

## Known gaps this fixture exposed

- The gateway target tool schema is a generated placeholder (`Tool exposed by <lambda>`); a real
  tool schema needs a first-class field or an authored `target_configuration`.
- `knowledge_base_configuration` is authored in the fixture because the compiler only sets the
  `type`; an embedding-model companion/handle is not modelled yet.
- The inference profile is standalone; it is not linked to the agent's `foundation_model`.
- Memory strategies, workload identity, OAuth/API-key credential providers and token-vault KMS are
  catalogued but not used by this fixture yet.
