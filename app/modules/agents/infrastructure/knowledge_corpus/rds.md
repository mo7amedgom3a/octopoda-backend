---
title: Amazon RDS for PostgreSQL best practices
url: https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_BestPractices.html
corpus: aws
service: rds
---
# Availability
Use Multi-AZ for production (`multi_az = true`), automated backups with a retention of 7-35 days,
and `deletion_protection = true`. A DB subnet group must span at least two Availability Zones.

# Security
Set `storage_encrypted = true` at creation, keep `publicly_accessible = false`, and allow access
only from the application security groups. Manage the master password with AWS Secrets Manager
(`manage_master_user_password = true`) instead of putting it in Terraform.

# Performance and cost
Choose Graviton classes (db.t4g, db.m7g, db.r7g), gp3 storage, and enable Performance Insights and
enhanced monitoring (`monitoring_interval = 60`). Use RDS Proxy when many Lambda functions connect.
