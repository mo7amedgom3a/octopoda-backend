---
title: Amazon VPC design for serverless workloads
url: https://docs.aws.amazon.com/vpc/latest/userguide/vpc-security-best-practices.html
corpus: aws
service: vpc
---
# Subnets
Create at least two private subnets in different Availability Zones for functions and databases,
and public subnets only for load balancers and NAT gateways. Size CIDR blocks for growth
(for example a /16 VPC with /24 subnets).

# Egress
Private subnets reach the internet through a NAT gateway (one per AZ for high availability).
Use gateway VPC endpoints for S3 and DynamoDB and interface endpoints for other AWS APIs to avoid
NAT data-processing charges and keep traffic private.

# Security groups
Security groups are stateful allow-lists. Reference other security groups instead of CIDR ranges
for traffic between tiers (load balancer → function → database).
