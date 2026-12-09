# `cost` module

> In-house cost engine. It takes a list of services (and, when known, their connections) and
> estimates the monthly bill, **including hidden costs** that single-resource calculators miss:
> NAT processing, cross-AZ traffic, internet egress, public IPv4 addresses, the Multi-AZ standby,
> backup storage and log ingestion. It uses no third-party pricing tool (no Infracost).

Status: **phases 1 and 2 are built.**
- Phase 1: the estimate engine, plus rate cards for `us-east-1` and `us-west-2`.
- Phase 2: AWS Price List ingestion, which keeps `cost.skus` current for every configured region.

Phase 3 (integrations) is next. See [Roadmap](#roadmap).

## Why it exists

Engineers who draw an architecture rarely know what it will cost, and the surprises come from how
services are *connected*, not from the boxes themselves. A Lambda in a private subnet writing to S3
without a gateway endpoint pays NAT processing on every byte. Octopoda stores the architecture as a
graph, so the engine can walk the edges and price those costs, explain the formula behind each
line, and suggest a cheaper alternative.

## Responsibilities

- Own the normalized pricing catalog: `cost.skus` (provider, service code, region, SKU code, unit,
  graduated tiers) and `cost.price_sources` (where each batch came from, with its checksum).
- Price each service's own cost through a per-type **handler**.
- Price connection-driven costs through graph **hidden-cost rules**.
- Apply **usage profiles** (`sandbox`, `growth`, `scale`) when real traffic is unknown. Callers can
  override any value for the whole estimate or for a single service.
- Report what it could not price (`unpriced`) and every assumption it made. It never returns a
  silent $0.

## Boundaries (what it does not do)

- **Does not call cloud pricing APIs during a request.** Estimates read prices already in
  Postgres. Ingestion is an offline job (a weekly Temporal Schedule, or `make ingest-aws-prices`).
- **Does not store estimates.** It returns them live. Version snapshots belong in `evidence`
  (phase 3, through evidence's inbound port).
- **Does not read cloud accounts or bills.** It works from public list prices only.
- **Does not modify the graph.** Optimization hints are text; proposals come from agents.

## How an estimate works

```
CostInput (services + connections + profile + overrides)
  → validate (unique ids, known parents, no dangling edges)
  → GraphContext (placement via parent chain: VPC, subnet tier, AZ; edges; ownership)
  → handlers: one per type key → own cost lines         (application/handlers/)
  → hidden rules: whole-graph pass → is_hidden lines    (application/hidden/)
  → CostEstimate (lines, totals by category/service, unpriced, assumptions, hints)
```

The engine (`application/engine.py`) is pure and synchronous. `CostService` loads the region's
SKUs once into a `MemoryPriceBook` and then runs it.

**Money:** unit rates are exact `Decimal` USD values, because Lambda requests cost $0.0000002
each, which is below one micro-dollar. Each line is rounded to integer micros, and the API
returns `monthlyCents` plus `monthlyMicros`. Every estimate also carries `priceDate` (the newest
SKU effective date that was loaded); evidence freezes it with the snapshot.

### Handlers (phase 1)

| Type key | Formula |
| --- | --- |
| `aws_instance` | hourly(instance_type) x 730 x count + root EBS volume |
| `aws_ebs_volume` | GB x rate; gp3 IOPS above 3,000 and throughput above 125 MiB/s; io1/io2 IOPS |
| `aws_db_instance` | hourly(engine, instance_class) x 730 + storage GB (postgres, mysql, mariadb) |
| `aws_lambda_function` | requests above 1M free + GB-seconds above 400k free (x86_64 / arm64) |
| `aws_s3_bucket` | tiered Standard storage + PUT/GET requests |
| `aws_lb` | hours + LCU/NLCU-hours (from requests/s and processed GB) |
| `aws_nat_gateway` | hours |
| `aws_sqs_queue` | API calls (3 per message) above 1M free; standard / FIFO |
| `aws_vpc_endpoint` | interface endpoints per AZ-hour; gateway endpoints are free |

Types in `handlers.FREE` (VPC, subnet, security groups, IAM, route tables, listeners and similar)
are explicitly $0. Any other type is reported as `unpriced`.

### Hidden-cost rules

| Rule | Detects | Charge / advice |
| --- | --- | --- |
| `nat_processing` | Private-subnet service with an edge to S3/DynamoDB/SQS/SNS/the internet, and a NAT in its VPC | NAT $/GB; suggests a free S3/DynamoDB gateway endpoint |
| `nat_idle` | NAT gateway with no private-subnet consumers | $0 advisory |
| `cross_az` | Edge between services in different AZs (ALB sources excluded) | $/GB, billed on both sides |
| `internet_egress` | `egress_to` / external edges, service `egress_gb`, or the profile's egress at public entry points | Tiered, pooled across the architecture (one 100 GB free allowance) |
| `public_ipv4` | NAT/EIP, internet-facing ALB (one per AZ), instances with public IPs | $0.005/address-hour |
| `rds_multi_az` | `multi_az = true` | Standby instance + storage as separate lines |
| `rds_backup_storage` | Retention above 1 day | Snapshot growth beyond the free 100% of storage |
| `log_ingestion` | Lambda (or `logs_enabled`) request logs | CloudWatch ingestion + storage; warns when retention is unset |
| `ebs_gp3_overage` | gp3 above the included IOPS/throughput | Emitted by the EBS handler |

### Usage keys

All keys are optional. They resolve in this order: profile preset, then `usageOverrides`, then the
service's `usage`.

`requests_per_month`, `storage_gb`, `egress_gb`, `edge_gb` (data on a connection without
`gbPerMonth`), `hours_per_month`, `count`, `avg_duration_ms`, `write_ratio`, `processed_gb`,
`lcu`, `calls_per_message`, `backup_gb`, `log_kb_per_request`, `logs_enabled`, `free_tier`.

Placement for a plain list without parents can go in `config`: `subnet_tier`,
`availability_zone`, `vpc_id`.

## Cost levers and scenarios

A **lever** (`application/levers.py`) is one input a handler or hidden rule reads, so turning it
moves the price exactly as the engine computes it. **Config** levers are Terraform attributes
(`instance_type`, `root_block_device.0.volume_size`, `multi_az`, `desired_count`…). **Usage**
levers are workload assumptions (`count`, `requests_per_month`, `avg_duration_ms`…). Enum options
(instance types and classes, EBS types) are listed from the price book for the region with their
unit price. The table per kind is `LEVERS`; the estimate-wide workload levers are `GLOBAL_LEVERS`.

`application/scenario.py` runs a what-if on top of one loaded price book (pure, ~20 ms for a small
architecture): baseline vs scenario, a **sensitivity** curve per requested lever (≤ 6 levers ×
≤ 12 points, current value always included, log-spaced for volumes), a **tornado** (each lever
alone at the neighbouring option / half–double / off–on, sorted by swing; levers that only mirror
the workload value are skipped) and a **range** (every workload volume ×0.5 and ×2 by default).

**Apply** (`scenario_changes.py`) splits the changes: config levers become `component.update` ops
on `/overrides/<top-level attribute>` in a **proposal** (origin `cost`) that a person accepts;
usage levers are saved in `cost.usage_assumptions`. The live estimate and evidence snapshots both
read the saved assumptions (profile, workload, per-component usage), so they price the same
workload. Request values still win over saved ones.

ECS: a task definition is priced × the summed `desired_count` of the services that run it
(matched by handle, family or id); `aws_ecs_service` itself has no separate charge.

## Rate cards

Prices live in `rate_cards/<provider>/<service>.yaml`; the format is in
`application/rate_cards.py`. Each card lists its regions, a `sourceUrl` and an `effectiveDate`.
Supported entry shapes are flat `rate`, graduated `tiers`, `prefix` + `rates` tables, and per-region
`regionOverrides`.

```bash
make cost-check        # validate cards, no database
make seed-cost-rates   # idempotent upsert into cost.skus + cost.price_sources
```

> **Rate cards are the fallback, not the source of truth.** They hold AWS on-demand list prices
> for `us-east-1` and `us-west-2`. The us-east-1 values were checked against the published price
> list (2026-11-25). Run the ingestion below for real, current prices in every configured region.
> A region with no prices returns `OCTO_COST_UNSUPPORTED_REGION`, listing the supported regions.

## Bedrock model inference is optional

The default estimate prices **infrastructure only** — AgentCore runtime/memory, vectors, S3, logs,
NAT and the rest. Bedrock model tokens are excluded because the foundation model and token volume
vary per deployment.

Set `include_model_tokens` on the Bedrock agent's service usage to add a model line. The engine then
uses `model` (or the agent's `foundation_model`), `model_calls_per_month`, and the usual
`input_tokens_per_month` / `output_tokens_per_month` overrides. Samples are kept in
`application/bedrock_models.py` and `rate_cards/aws/bedrock_models.yaml`; the UI reads them from
`GET /v1/cost/models` (Claude 3.5 Sonnet, Claude 3 Haiku, DeepSeek V3.2, DeepSeek R1, Nova Pro).

## Price ingestion (phase 2)

AWS publishes unauthenticated bulk price files. The ingester streams them, keeps only the rows the
handlers price, and upserts them with the same SKU codes as the rate cards. No AWS credentials and
no third-party tool are involved.

```
offers/index.json → offer → currentRegionIndexUrl
region_index.json → current file for (offer, region)
  → skip if its published version equals cost.price_sources.checksum (unchanged)
  → stream index.csv line by line; parse only OnDemand rows
  → per-offer mapper (application/ingest/aws_mappers.py) → ParsedPrice | None
  → SkuAssembler: one SKU per code, rows → contiguous tiers (overlaps are rejected and reported)
  → upsert (source=aws_bulk) + prune this offer's stale SKUs + record the version
```

- **Offers:** `AWSQueueService`, `AWSELB`, `AmazonVPC`, `AmazonCloudWatch`, `AmazonS3`,
  `AWSLambda`, `AWSDataTransfer`, `AmazonRDS`, `AmazonApiGateway`, `AmazonECR`, `AmazonECS`,
  `AWSEvents`, `awskms`, `AWSSecretsManager`, `AmazonDynamoDB`, `AmazonBedrockAgentCore`, and
  `AmazonEC2` (instances, EBS, and NAT gateways, which AWS bills under EC2).
- **Discovery:** the client reads the global `offers/v1.0/aws/index.json` once, then follows each
  offer's `currentRegionIndexUrl`. No AWS credentials are used.
- **Precedence:** ingested prices always win. A rate-card reseed only updates rows that came from a
  rate card, so cards fill gaps and never undo an ingest.
- **Free tiers** are separate `Global-…` rows in the files. They are ignored, because the engine
  applies always-free allowances itself (Lambda, SQS, 100 GB of egress).
- **Coverage check:** each offer declares the codes the handlers need (`EXPECTED`). An ingest that
  doesn't produce one reports it as `missing`. This catches regions whose files are shaped
  differently. Example: SQS usage types are `Requests-RBP` in us-east-1 but `USW2-Requests-Tier1`
  in us-west-2, so the mapper keys on `Queue Type` instead.
- **Size:** AmazonEC2 is about 300 MB per region. It is streamed and never stored, and no database
  transaction stays open during a download.

```bash
make ingest-aws-prices                                    # every offer, COST_PRICING_REGIONS
make ingest-aws-prices args="--regions eu-west-1 --offers AmazonRDS"
make ingest-aws-prices args="--force"                     # re-ingest unchanged files
make ingest-aws-prices args="--temporal"                  # run PricingIngestWorkflow on the worker
```

**Scheduling.** Set `COST_PRICING_INGEST_ENABLED=true`. The worker then creates (or updates) the
Temporal Schedule `cost-pricing-ingest` on startup, using `COST_PRICING_SCHEDULE_CRON` (default
`0 3 * * 1`, Mondays 03:00 UTC) and `COST_PRICING_REGIONS`.

`PricingIngestWorkflow` runs one `ingest_aws_offer` activity per offer and region:
- 2 h timeout, 5 min heartbeat, 3 retries;
- overlapping runs are skipped;
- a pair that keeps failing is reported in `failures` and the rest carry on.

To add a region, add it to each card's `regions` (with `regionOverrides` where its prices differ)
and reseed. To add a service, add a card, a handler in `application/handlers/`, and its SKUs to
`REQUIRED_SKUS` in `tests/unit/test_cost_pricing.py`.

## Folder map

```
module.py                  ModuleSpec (router, workflow, activity, schedule hook)
api/                       router.py (5 routes), schemas.py (camelCase)
application/
  engine.py                validate → handlers → hidden rules → totals
  services.py              CostService (implements CostPort), graph_to_input, rate-card sync
  scope.py                 PricingScope: charge / charge_pooled / gap / assume / note
  graph_context.py         placement + edges over the input
  usage.py                 profiles + resolution
  levers.py                cost levers per kind (config/usage), options from the price book
  scenario.py              what-if: breakdown, sensitivity, tornado, range
  scenario_changes.py      client lever values → validated levers, proposal ops, usage assumptions
  handlers/, hidden/       pricing logic (one file per family / rule)
  rate_cards.py            YAML → Sku; price_book.py: MemoryPriceBook
  ingest/                  aws_mappers.py (offer → mapper, EXPECTED), assembler.py, service.py
domain/                    entities (Sku, PriceTier, PriceSource), inputs, estimate, pricing math
ports/inbound.py           CostPort; ports/outbound.py: ArchitectureGraphSource, PriceListSource
adapters/warehouse_adapter.py   WarehousePort.get_graph → public ids, overrides ← injected;
                           WarehouseScenarioProposer (scenario config levers → proposal)
infrastructure/            models (schema "cost"), mappers, SqlSkuRepository, aws_pricing.py (httpx)
workflows/                 PricingIngestWorkflow, ingest_aws_offer activity, schedule.py
rate_cards/aws/*.yaml      version-controlled prices
```

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/cost/estimates` | Price a plain list: `{defaultRegion, profile, usageOverrides, services[], connections[]}` |
| `POST` | `/v1/architectures/{architecture}/cost-estimate` | Price the live graph: `{profile, region?, usageOverrides, serviceUsage}` (`serviceUsage` keyed by `cmp_…` id or handle) |
| `POST` | `/v1/architectures/{architecture}/cost-scenario` | What-if: `{profile?, region?, changes: {services: {<cmp id or handle>: {<lever>: value}}, global: {<lever>: value}}, sensitivity: [{serviceId?, lever}], tornado, tornadoLimit, range, rangeFactors}` → baseline, scenario, per-service levers, analyses. Nothing is saved |
| `POST` | `/v1/architectures/{architecture}/cost-scenario/apply` | `{changes, profile?, title?}`: usage levers → saved assumptions, config levers → a proposal (`proposalId`) |
| `GET` | `/v1/cost/profiles` | Usage presets |

The architecture routes need the viewer role or the `arch:read` scope (apply: engineer or
`arch:write`), and respect token project pinning. Lever keys inside `changes` are the engine's
names (`instance_type`), not camel-cased; an unknown lever or out-of-range value is a 422 whose
`paths` names it. Errors: `OCTO_COST_INVALID_INPUT` (422), `OCTO_COST_UNSUPPORTED_REGION` (422),
`OCTO_COST_UNSUPPORTED_PROVIDER` (422), `OCTO_COST_PRICES_NOT_LOADED` (503).

## Data ownership

| Table | Entity | Notes |
| --- | --- | --- |
| `cost.skus` | `Sku` | Global (no `org_id`); unique on provider, service_code, region, sku_code, purchase_option; GIN on `attributes` |
| `cost.price_sources` | `PriceSource` | One row per rate card / bulk file; checksum + effective date |
| `cost.usage_assumptions` | `UsageAssumptionRecord` | One row per architecture (`org_id` indexed): profile, workload overrides, per-component usage. Migration `0016_cost_usage_assumptions` |

Migration `0005_cost_pricing` created these tables and dropped the unused `catalog.prices` and
`catalog.price_dimensions`.

## Testing focus

- `tests/unit/test_cost_pricing.py`: tier arithmetic, rate-card parsing and validation, required
  SKUs in every region, usage resolution, placement.
- `tests/unit/test_cost_engine.py`: each handler, each hidden rule (positive and negative), a golden
  architecture ($250.34/month, of which $124.70 is hidden), validation, the service layer, graph
  mapping.
- `tests/integration/test_cost_api.py`: both endpoints against Postgres, auth, and tenant isolation.
- `tests/unit/test_cost_ingest.py`: mappers (rows copied from real price files), tier assembly,
  the ingest service (unchanged, forced, not offered, prune, missing), the CSV client over
  `httpx.MockTransport`, and the schedule.
- `tests/integration/test_cost_ingest_repo.py`: precedence between ingested and rate-card rows,
  and pruning.

## Roadmap

1. **Done:** engine, hidden-cost rules, rate cards, API.
2. **Done:** AWS Price List ingestion, with a weekly Temporal Schedule, a CLI, pruning and coverage
   checks.
3. **Integrations:**
   - **Done (30 Nov 2026):** version snapshots through evidence — `evidence` calls
     `CostPort.estimate` with a version's components/connections and stores an immutable estimate
     plus per-component lines (`EVIDENCE` owns the rows, `cost` owns the prices).
   - Proposal cost delta: **read endpoint delivered** (`GET /v1/proposals/{p}/impact` prices the
     live and planned graphs); persisting `ProposalImpact.cost_delta_cents` on the proposal is
     still open.
   - An `estimate_cost` agent/MCP tool (needed by Adel; evidence currently exposes the estimate).
   - Reserved and Savings Plan comparisons.
   - DynamoDB, ElastiCache, CloudFront, EKS/ECS, Aurora.
   - GCP, Azure and PaaS rate cards.
