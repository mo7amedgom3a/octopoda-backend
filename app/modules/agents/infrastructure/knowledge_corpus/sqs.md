---
title: Amazon SQS best practices
url: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-best-practices.html
corpus: aws
service: sqs
---
# Queues
Standard queues give at-least-once delivery and best-effort ordering; FIFO queues give ordering
and exactly-once processing within a message group at lower throughput. Consumers must be
idempotent with standard queues.

# Visibility timeout and retention
Set `visibility_timeout_seconds` to at least six times the consumer Lambda timeout. Default message
retention is 4 days; the maximum is 14 days (1,209,600 seconds).

# Dead-letter queues
Create a dead-letter queue of the same type (standard or FIFO) and attach it with a redrive policy
(`maxReceiveCount`, commonly 3-5). Give the DLQ a longer retention than the source queue.

# Encryption
Enable server-side encryption with SQS-managed keys (`sqs_managed_sse_enabled = true`) or a KMS key.
