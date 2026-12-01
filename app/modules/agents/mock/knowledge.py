"""A small static knowledge corpus standing in for ``search_knowledge`` (RAG) until embeddings
exist. Public AWS guidance only; keyword-scored, deterministic."""

from __future__ import annotations

import re

from app.modules.agents.ports.outbound import JsonDict

_CORPUS: tuple[JsonDict, ...] = (
    {
        "title": "Reliability pillar: use dead-letter queues",
        "url": "https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html",
        "keywords": ["dlq", "dead", "letter", "queue", "sqs", "retry", "poison"],
        "snippet": "Configure a dead-letter queue so messages that repeatedly fail processing are isolated "
        "for analysis instead of blocking the source queue.",
    },
    {
        "title": "Amazon RDS Multi-AZ deployments",
        "url": "https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.MultiAZ.html",
        "keywords": ["rds", "database", "multi", "az", "failover", "availability", "postgres"],
        "snippet": "Multi-AZ keeps a synchronous standby in another Availability Zone and fails over "
        "automatically during planned maintenance or an outage.",
    },
    {
        "title": "AWS Graviton for Lambda",
        "url": "https://docs.aws.amazon.com/lambda/latest/dg/foundation-arch.html",
        "keywords": ["graviton", "arm64", "lambda", "cost", "cheaper", "price", "performance"],
        "snippet": "Functions on the arm64 architecture (Graviton2) can achieve up to 34% better "
        "price performance than x86_64.",
    },
    {
        "title": "S3 default encryption",
        "url": "https://docs.aws.amazon.com/AmazonS3/latest/userguide/default-bucket-encryption.html",
        "keywords": ["s3", "bucket", "encrypt", "encryption", "kms", "security"],
        "snippet": "All new objects are encrypted with SSE-S3 by default; use SSE-KMS when you need "
        "key policies, rotation control and CloudTrail visibility of key use.",
    },
    {
        "title": "SQS server-side encryption",
        "url": "https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-server-side-encryption.html",
        "keywords": ["sqs", "queue", "encrypt", "encryption", "security", "sse"],
        "snippet": "SQS-managed SSE encrypts message bodies at rest with no key management.",
    },
    {
        "title": "Gateway endpoints for Amazon S3",
        "url": "https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html",
        "keywords": ["nat", "s3", "endpoint", "cost", "data", "transfer", "vpc"],
        "snippet": "Gateway endpoints for S3 have no hourly or data processing charge, unlike traffic "
        "routed through a NAT gateway.",
    },
    {
        "title": "Lambda scaling and concurrency",
        "url": "https://docs.aws.amazon.com/lambda/latest/dg/lambda-concurrency.html",
        "keywords": ["lambda", "scale", "rps", "concurrency", "throughput", "production"],
        "snippet": "Concurrency is requests per second times average duration; reserve or provision "
        "concurrency for latency-sensitive functions at sustained load.",
    },
    {
        "title": "Security pillar: least privilege",
        "url": "https://docs.aws.amazon.com/wellarchitected/latest/security-pillar/permissions-management.html",
        "keywords": ["iam", "least", "privilege", "permissions", "security", "role", "harden"],
        "snippet": "Grant only the actions a workload needs on the specific resources it uses.",
    },
)
_WORD = re.compile(r"[a-z0-9]+")


class StaticKnowledge:
    async def search(self, query: str, *, limit: int) -> list[JsonDict]:
        words = set(_WORD.findall(query.lower()))
        scored = sorted(
            ((len(words & set(entry["keywords"])), index, entry) for index, entry in enumerate(_CORPUS)),
            key=lambda item: (-item[0], item[1]),
        )
        return [
            {"title": entry["title"], "url": entry["url"], "snippet": entry["snippet"], "score": score}
            for score, _, entry in scored[:limit]
            if score > 0
        ]


__all__ = ["StaticKnowledge"]
