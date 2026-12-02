---
title: Well-Architected security for the Octopoda MVP kinds
url: https://docs.aws.amazon.com/wellarchitected/latest/security-pillar/welcome.html
corpus: well-architected
---
# Encryption at rest
Encrypt data at rest everywhere. S3 encrypts new objects with SSE-S3 by default; use SSE-KMS when
you need key policies, rotation control and CloudTrail records of key use. Turn on
`storage_encrypted` for RDS (it can only be set when the instance is created) and
`sqs_managed_sse_enabled` (or a KMS key) for SQS queues.

# Least privilege
Give every Lambda function its own IAM role with only the actions and resources it needs; avoid
wildcard actions such as `s3:*` or resources such as `*`. Prefer resource-level permissions on
the specific queue, bucket or table.

# Private by default
Keep databases private: `publicly_accessible = false`, in private subnets, reachable only from the
security groups of the functions that use them. Block public access on S3 buckets unless the
bucket is a deliberate public website. Security groups should allow the minimum ports from the
minimum sources; avoid `0.0.0.0/0` ingress except on public load balancer listeners (80/443).

# Traceability
Enable AWS X-Ray tracing on Lambda (`tracing_config { mode = "Active" }`), keep CloudWatch log
groups with an explicit retention, and enable enhanced monitoring on RDS. Load balancers should
drop invalid HTTP header fields and have deletion protection in production.

# Findings
Static scanners (Checkov, Trivy, TFLint) map rules such as CKV_AWS_19/145 (S3 encryption),
CKV_AWS_21 (S3 versioning), CKV_AWS_27 (SQS encryption), CKV_AWS_16 (RDS encryption), CKV_AWS_17
(RDS not public), CKV_AWS_157 (RDS Multi-AZ), CKV_AWS_50 (Lambda X-Ray), CKV_AWS_115 (Lambda
concurrency limit) and CKV_AWS_338 (log retention) to components, so a fix is a proposal on the
component that owns the finding.
