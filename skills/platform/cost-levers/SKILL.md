---
name: cost-levers
description: Which inputs drive each AWS service's monthly cost in Octopoda's estimate (instance type, count, storage, memory, requests…), how to read the scenario analyses (sensitivity, tornado, range), and how to turn a saving into a proposal. Use when explaining a cost, comparing options or proposing a saving.
metadata:
  lifecycle-status: active
  domain: cost
---

# Cost levers

Octopoda prices an architecture with its own engine: one handler per resource type plus
hidden-cost rules (NAT processing, cross-AZ traffic, egress, public IPv4, RDS Multi-AZ and
backups, log ingestion). A **lever** is one input that engine reads. There are two kinds:

- **Config levers** are Terraform attributes on the component (`instance_type`, `allocated_storage`,
  `memory_size`, `multi_az`, `desired_count`). Changing one is a change to the architecture, so it
  becomes a **proposal** that a person accepts.
- **Usage levers** are workload assumptions (`requests_per_month`, `storage_gb`, `count`,
  `avg_duration_ms`). The graph does not hold them; they are saved as the architecture's usage
  assumptions. Estimate-wide ones (requests, storage, egress, edge transfer) come from the usage
  profile (sandbox, growth, scale) unless overridden.

## Levers per kind

| Kind | Config levers | Usage levers |
|------|---------------|--------------|
| `aws_instance` | `instance_type`, root volume size and type | `count`, `hours_per_month` |
| `aws_ebs_volume` | `type`, `size`, `iops`, `throughput` | |
| `aws_db_instance` | `instance_class`, `allocated_storage`, `storage_type`, `multi_az`, `backup_retention_period` | `hours_per_month` |
| `aws_rds_cluster` (Aurora Serverless v2) | minimum ACU | average ACU, storage, I/O requests |
| `aws_lambda_function` | `memory_size`, architecture (arm64 is ~20% cheaper per GB-second) | requests, average duration |
| `aws_ecs_task_definition` / `aws_ecs_service` | task `cpu`, `memory`; service `desired_count` (tasks are priced on the task definition × running tasks) | |
| `aws_sqs_queue`, `aws_sns_topic`, `aws_cloudwatch_event_bus` | `fifo_queue` (SQS) | messages / events |
| `aws_s3_bucket` | | storage, requests, share of writes |
| `aws_dynamodb_table` | | requests, share of reads, storage |
| `aws_lb`, `aws_nat_gateway` | | hours; LB requests and processed GB |
| API Gateway, CloudFront, KMS, Secrets Manager | | requests (CloudFront also egress) |

## Reading the analyses

- **Sensitivity**: the monthly total at a series of values of one lever, everything else held.
  A steep curve means the lever matters; a flat one means stop tuning it.
- **Tornado**: each lever moved alone to a lower and a higher value (the neighbouring option,
  half/double a volume, off/on). The widest bars are where a decision moves the bill most.
- **Range**: every workload volume scaled down and up (×0.5 and ×2 by default). A wide band means
  the estimate depends on traffic you have not measured yet; say so instead of quoting one number.

## Proposing a saving

1. Read the estimate (`get_estimate`) and find the services with the largest share and the
   widest tornado bars.
2. Prefer config changes that keep behaviour: Graviton (`t4g`, `m6g`, `db.t4g`, Lambda `arm64`),
   right-sized instance classes, gp3 over gp2, shorter log retention, Multi-AZ only for production.
3. State the monthly delta and what the person gives up (headroom, availability, burst credits).
4. Never change a usage assumption to make a number look smaller: usage is the person's forecast.
