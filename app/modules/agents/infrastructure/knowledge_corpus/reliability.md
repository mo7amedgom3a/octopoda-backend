---
title: Well-Architected reliability for serverless and data services
url: https://docs.aws.amazon.com/wellarchitected/latest/reliability-pillar/welcome.html
corpus: well-architected
---
# Design for failure
Assume components fail. Spread workloads across at least two Availability Zones, make retries
idempotent, and isolate failures so one bad message or one slow dependency does not stop the
whole system.

# Dead-letter queues
Configure a dead-letter queue (DLQ) for every SQS queue and asynchronous Lambda invocation. A
message that repeatedly fails processing moves to the DLQ after `maxReceiveCount` attempts
(a redrive policy on the source queue) instead of retrying forever and blocking the queue. Keep
DLQ retention longer than the source queue (for example 14 days, the SQS maximum) and alarm on
`ApproximateNumberOfMessagesVisible` of the DLQ.

# Databases: Multi-AZ, backups and protection
Run production Amazon RDS databases as Multi-AZ deployments: a synchronous standby in another
Availability Zone takes over automatically during an outage or maintenance. Keep automated
backups (`backup_retention_period` of at least 7 days; up to 35) so point-in-time recovery is
possible, and turn on `deletion_protection` so a database cannot be deleted by accident.

# Many Lambda functions in front of a database
Lambda scales out quickly and every concurrent execution may open its own database connection.
Put Amazon RDS Proxy between Lambda and RDS to pool connections, and cap concurrency with
reserved concurrency where the database cannot absorb bursts.

# Networks with one subnet
A VPC with a single subnet places everything in one Availability Zone. Create subnets in at
least two Availability Zones and spread functions, load balancers and databases across them.

# Timeouts and retries
Set explicit timeouts. An SQS visibility timeout should be at least six times the timeout of
the Lambda function that consumes the queue, so a message is not delivered twice while it is
still being processed.
