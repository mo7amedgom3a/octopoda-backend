# Variable candidates per kind

Attributes worth lifting into variables, by Terraform type. Anything not listed stays literal
unless the person asks for it. Never bind references the exporter injects (subnet, VPC, role,
security group ids).

| Kind | Bind | Suggested type and validation |
|------|------|-------------------------------|
| `aws_instance` | `instance_type` | `string`, `can(regex("^[a-z0-9]+\\.[a-z0-9]+$", …))` |
| `aws_instance` | `root_block_device[0].volume_size` | `number`, `>= 8` |
| `aws_db_instance` | `instance_class` | `string`, starts with `db.` |
| `aws_db_instance` | `allocated_storage`, `max_allocated_storage` | `number`, `>= 20` |
| `aws_db_instance` | `multi_az`, `deletion_protection` | `bool` |
| `aws_db_instance` | `backup_retention_period` | `number`, `0–35` |
| `aws_rds_cluster` | `serverlessv2_scaling_configuration[0].min_capacity` / `max_capacity` | `number`, `0–256`, min ≤ max |
| `aws_rds_cluster` | `backup_retention_period`, `deletion_protection` | as for RDS |
| `aws_lambda_function` | `memory_size` | `number`, `128–10240` |
| `aws_lambda_function` | `timeout` | `number`, `1–900` |
| `aws_lambda_function` | `reserved_concurrent_executions` | `number`, `>= -1` |
| `aws_ecs_service` | `desired_count` | `number`, `>= 0` |
| `aws_ecs_task_definition` | `cpu`, `memory` | `string` (Fargate takes strings) |
| `aws_cloudwatch_log_group` | `retention_in_days` | `number`, one of the CloudWatch retention values |
| `aws_sqs_queue` | `visibility_timeout_seconds`, `message_retention_seconds` | `number` |
| `aws_dynamodb_table` | `billing_mode` | `string`, `PAY_PER_REQUEST` or `PROVISIONED` |
| `aws_vpc` | `cidr_block` | `string`, `can(cidrhost(…, 0))` |
| `aws_subnet` | `cidr_block` | `string`, `can(cidrhost(…, 0))` |
| `aws_s3_bucket` | `force_destroy` | `bool` |
| `aws_cloudfront_distribution` | `price_class` | `string`, `PriceClass_100/200/All` |

## Naming the variable

Name it after what the value means for the workload: `orders_db_instance_class`,
`api_fn_memory_mb`, `log_retention_days`. When one variable binds the same attribute on every
component of a kind, drop the component part: `lambda_memory_size`.
