"""RAG building blocks without a database: chunking, rank fusion, fallback."""

from __future__ import annotations

import pytest

from app.modules.agents.application.knowledge import HybridKnowledge, chunk_text, content_hash, fuse
from app.modules.agents.domain.entities import KnowledgeChunk
from app.modules.agents.infrastructure.knowledge_corpus import builtin_sources, catalog_sources
from app.modules.agents.mock.knowledge import StaticKnowledge


def test_chunks_follow_headings_and_keep_the_section_path() -> None:
    text = "intro line\n\n# Queues\nuse a DLQ\n\n## Retention\n14 days max\n\n# Databases\nMulti-AZ\n"
    passages = chunk_text("SQS guide", text)
    assert [passage.title for passage in passages] == [
        "SQS guide",
        "SQS guide / Queues",
        "SQS guide / Queues / Retention",
        "SQS guide / Databases",
    ]
    assert passages[2].content == "14 days max"


def test_long_sections_split_with_overlap() -> None:
    paragraphs = "\n\n".join(f"paragraph {index} " + "word " * 120 for index in range(12))
    passages = chunk_text("Long", paragraphs, max_chars=1_000)
    assert len(passages) > 4
    assert all(len(passage.content) <= 1_300 for passage in passages)


def test_fusion_rewards_agreement() -> None:
    a, b, c = (KnowledgeChunk(corpus="x", source_uri=f"u{i}", content=str(i)) for i in range(3))
    fused = fuse([[a, b], [b, c]])
    assert fused[0][0] is b  # in both rankings


@pytest.mark.asyncio
async def test_empty_store_falls_back_to_the_static_corpus() -> None:
    class Empty:
        async def keyword(self, query: str, *, limit: int) -> list[KnowledgeChunk]:
            return []

    backend = HybridKnowledge(Empty(), None, fallback=StaticKnowledge())  # type: ignore[arg-type]
    passages = await backend.search("dead letter queue", limit=2)
    assert passages and "dead-letter" in passages[0]["url"]


def test_builtin_corpus_and_catalog_documents() -> None:
    sources = builtin_sources()
    assert {source.corpus for source in sources} >= {"aws", "well-architected", "octopoda"}
    assert all(source.uri.startswith(("https://", "octopoda://")) for source in sources)
    kinds = catalog_sources(
        [{"typeKey": "aws_lambda_function", "allowedParents": ["aws_subnet"], "connections": []}]
    )
    assert "Allowed parents: aws_subnet" in kinds[0].text and kinds[0].service == "lambda"
    assert content_hash("a", "b") != content_hash("a", "c")
