"""RAG on real Postgres: idempotent ingest, hybrid retrieval, and recall@5 on the built-in corpus
(A-RAG-05: ≥ 0.8). Everything runs in one transaction that is rolled back."""

import asyncio
import hashlib
import math

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.modules.agents.application.knowledge import HybridKnowledge, KnowledgeIngestor
from app.modules.agents.domain.value_objects import EMBEDDING_DIMENSIONS
from app.modules.agents.infrastructure.knowledge import SqlKnowledgeStore
from app.modules.agents.infrastructure.knowledge_corpus import builtin_sources
from tests.integration.test_agents_api import _database_ready

pytestmark = pytest.mark.skipif(not _database_ready(), reason="agents schema not available")

#: question → acceptable sources (any of them in the top 5 counts as a hit)
EVAL: tuple[tuple[str, set[str]], ...] = (
    ("dead letter queue for sqs messages that keep failing", {"sqs", "reliability"}),
    ("rds multi-az automatic failover", {"rds", "reliability"}),
    ("is graviton cheaper for lambda", {"cost", "lambda"}),
    ("nat gateway charges for s3 traffic", {"cost", "networking", "s3"}),
    ("encrypt an s3 bucket with kms", {"security", "s3"}),
    ("many lambda functions connecting to postgres", {"reliability", "rds"}),
    ("drop invalid http header fields on the load balancer", {"alb", "security"}),
    ("cloudwatch log retention", {"cost", "security"}),
    ("visibility timeout for a queue consumed by lambda", {"sqs", "reliability"}),
    ("how do I declare a connection between two components in .octo", {"dsl"}),
)


def _source_key(url: str) -> str:
    for key, needle in (
        ("sqs", "sqs-best-practices"),
        ("rds", "CHAP_BestPractices"),
        ("lambda", "lambda/latest/dg/best-practices"),
        ("s3", "AmazonS3"),
        ("alb", "elasticloadbalancing"),
        ("networking", "vpc/latest"),
        ("reliability", "reliability-pillar"),
        ("security", "security-pillar"),
        ("cost", "cost-optimization-pillar"),
        ("dsl", "octopoda://docs/dsl"),
    ):
        if needle in url:
            return key
    return url


class HashEmbedder:
    """Deterministic bag-of-words vectors: enough to exercise the pgvector half for real."""

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * EMBEDDING_DIMENSIONS
        for word in text.lower().split():
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBEDDING_DIMENSIONS] += 1.0  # noqa: S324
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


async def _scenario() -> tuple[dict[str, object], dict[str, object], float, float, list[dict[str, object]]]:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine)() as session, session.begin():
            store = SqlKnowledgeStore(session)
            first = (await KnowledgeIngestor(store, HashEmbedder()).ingest(builtin_sources())).to_dict()
            again = (await KnowledgeIngestor(store, HashEmbedder()).ingest(builtin_sources())).to_dict()
            keyword = HybridKnowledge(store, None)
            hybrid = HybridKnowledge(store, HashEmbedder())

            async def recall(backend: HybridKnowledge) -> float:
                hits = 0
                for question, expected in EVAL:
                    found = {
                        _source_key(str(item["url"])) for item in await backend.search(question, limit=5)
                    }
                    hits += bool(found & expected)
                return hits / len(EVAL)

            keyword_recall, hybrid_recall = await recall(keyword), await recall(hybrid)
            sample = await hybrid.search("dead letter queue", limit=3)
            await session.rollback()
            return first, again, keyword_recall, hybrid_recall, sample
    finally:
        await engine.dispose()


def test_ingest_is_idempotent_and_retrieval_meets_recall() -> None:
    first, again, keyword_recall, hybrid_recall, sample = asyncio.run(_scenario())
    assert again["added"] == 0 and again["removed"] == 0  # nothing changed, nothing rewritten
    assert keyword_recall >= 0.8, keyword_recall
    assert hybrid_recall >= 0.8, hybrid_recall
    assert sample and {"title", "url", "snippet", "score", "corpus"} <= set(sample[0])
    assert first["chunks"] >= 40
