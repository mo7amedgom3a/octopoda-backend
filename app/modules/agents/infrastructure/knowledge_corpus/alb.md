---
title: Application Load Balancer best practices
url: https://docs.aws.amazon.com/elasticloadbalancing/latest/application/introduction.html
corpus: aws
service: elb
---
# Listeners
Terminate TLS on an HTTPS listener with an ACM certificate and redirect HTTP to HTTPS. Use a
modern TLS security policy.

# Hardening
Enable `drop_invalid_header_fields`, `enable_deletion_protection` in production, and access logs
to S3. Place the load balancer in public subnets across at least two Availability Zones and attach
AWS WAF for internet-facing applications.

# Targets
Lambda functions can be ALB targets directly. Configure health checks and deregistration delay to
match the application.
