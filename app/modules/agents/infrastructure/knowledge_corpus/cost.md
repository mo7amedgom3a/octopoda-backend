---
title: Well-Architected cost optimization for serverless and RDS
url: https://docs.aws.amazon.com/wellarchitected/latest/cost-optimization-pillar/welcome.html
corpus: well-architected
---
# Graviton
AWS Lambda functions on the arm64 architecture (Graviton2) are priced about 20% lower per
GB-second than x86_64 and can deliver up to 34% better price performance. Graviton RDS instance
classes (db.t4g, db.m6g/m7g, db.r6g/r7g) are typically about 10% cheaper than the comparable
Intel classes (db.t3, db.m5, db.r5).

# Right-sizing
Size Lambda memory from measured duration: more memory also adds CPU, so a higher setting can
cost less if the function finishes faster. Right-size RDS instances from CPU and memory metrics
and use storage autoscaling instead of over-provisioning.

# Data transfer and NAT
NAT gateways charge per hour and per GB processed. Traffic from private subnets to S3 or DynamoDB
can use a gateway VPC endpoint, which has no hourly or data-processing charge, instead of going
through the NAT gateway.

# Logs
CloudWatch log groups keep data forever by default. Set a retention (for example 30 days for
application logs, longer only where compliance requires it) to stop paying for logs nobody reads.

# Savings Plans
Compute Savings Plans cover Lambda and Fargate usage; RDS Reserved Instances cover steady database
usage. Commit only to the baseline that runs all month.
