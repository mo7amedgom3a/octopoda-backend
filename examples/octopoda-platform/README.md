# `octopoda-platform` — the platform account, without the proof accounts

A `.octo` sample of the Octopoda platform account from
`docs/octopoda-architecture (1).drawio` (diagram 3, “AWS serverless solution”). It keeps the
customer-facing platform plane and deliberately leaves out the accounts the proof flow adds:

- **No Proving Ground hub account**, no pool accounts, no Innovation Sandbox leases.
- **No Management account** (billing/CUR/Athena only).
- **Sandboxes are one EC2 instance**, not an ECS/Fargate service.

## What is in it

- Route 53 → CloudFront → S3 web app, with an ACM certificate.
- HTTP API → control-plane Lambda.
- SQS and EventBridge → async worker Lambda.
- DynamoDB (`platform-runs`), S3 artifacts/docs/web, SQS, EventBridge.
- **AgentCore container:** runtime + endpoint, gateway + Lambda MCP target, memory, code
  interpreter and browser.
- **Bedrock container:** agent + alias, guardrail + version, knowledge base + S3 data source,
  inference profile.
- EC2 sandbox in a private subnet, with a security group and NAT egress.
- KMS key + alias, Secrets Manager secret, log groups, ECR image, S3 Vectors index.

The two group containers are catalog kinds with `placement.container: true` and no Terraform
resource. They organise the canvas and the `.octo` tree; the exporter skips them and renders their
children as normal resources.

## Validate it

```bash
uv run pytest -q tests/unit/test_reference_architectures.py::test_octopoda_platform_reference_architecture
```

The test parses, compiles, exports and runs `terraform fmt`; with the pinned provider cache it also
runs `terraform init -backend=false` and `terraform validate`.

## Cost note

By default this sample prices **infrastructure only**. Bedrock model inference is excluded because
the model and token volume change per deployment. The Cost page's What-if panel has an
**Include model inference** toggle, a model picker (Claude 3.5 Sonnet, Claude 3 Haiku, DeepSeek
V3.2, DeepSeek R1, Nova Pro) and a calls/month field; the total updates from that scenario without
changing the stored estimate.

The old `growth` figure of ~$52.5K/month was the optional model scenario at 5M calls × 1,000 input
+ 500 output tokens, not the infrastructure baseline. AgentCore runtime is still modelled as 2 vCPU
/ 4 GB running all month; set `hours_per_month` to the real active hours.
