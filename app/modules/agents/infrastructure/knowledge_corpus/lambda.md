---
title: AWS Lambda best practices
url: https://docs.aws.amazon.com/lambda/latest/dg/best-practices.html
corpus: aws
service: lambda
---
# Configuration
Choose the newest supported runtime (for example python3.13 or nodejs22.x), the arm64
architecture unless a dependency needs x86_64, explicit `timeout` and `memory_size`, and
environment variables without secrets (read secrets from AWS Secrets Manager or SSM Parameter
Store at runtime).

# Networking
Attach a function to a VPC only when it needs private resources such as an RDS database. A VPC
function reaches the internet and AWS APIs through a NAT gateway or VPC endpoints.

# Event sources
For SQS triggers, use a batch size and maximum batching window that match the workload, report
batch item failures so only failed messages are retried, and configure a dead-letter queue on
the source queue. For asynchronous invocations, configure an on-failure destination or DLQ.

# Concurrency
Reserved concurrency caps a function and protects downstream systems; provisioned concurrency
removes cold starts for latency-sensitive functions at an hourly cost.
