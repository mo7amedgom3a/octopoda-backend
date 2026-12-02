"""``KnowledgeStore`` over ``agents.knowledge_chunks`` and an ``Embedder`` over LangChain.

Keyword search uses the weighted tsvector expression (``websearch_to_tsquery``, GIN index); vector
search uses pgvector cosine distance (HNSW index). Only the global corpus (``org_id`` null) is
searched today; org corpora (ADRs, runbooks) slot in by adding the org filter.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from langchain_core.embeddings import Embeddings
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.domain.entities import KnowledgeChunk
from app.modules.agents.infrastructure.mappers import knowledge_chunk_to_entity
from app.modules.agents.infrastructure.models import KnowledgeChunkRow

_GLOBAL = KnowledgeChunkRow.org_id.is_(None)
#: The exact expression of the ``ix_knowledge_chunks_tsv`` GIN index (migration 0012), so the
#: planner uses the index.
TSV: sa.ColumnClause[Any] = sa.literal_column(
    "(setweight(to_tsvector('english'::regconfig, coalesce(agents.knowledge_chunks.title, '')), 'A') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(agents.knowledge_chunks.content, '')), 'B'))"
)


class SqlKnowledgeStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def hashes(self, corpus: str, source_uri: str) -> set[str]:
        rows = await self._session.scalars(
            sa.select(KnowledgeChunkRow.content_hash).where(
                _GLOBAL, KnowledgeChunkRow.corpus == corpus, KnowledgeChunkRow.source_uri == source_uri
            )
        )
        return set(rows.all())

    async def insert(self, chunks: Sequence[KnowledgeChunk]) -> None:
        if not chunks:
            return
        values = [
            {
                "id": chunk.id,
                "org_id": chunk.org_id,
                "corpus": chunk.corpus,
                "source_uri": chunk.source_uri,
                "title": chunk.title,
                "service": chunk.service,
                "region": chunk.region,
                "content": chunk.content,
                "content_hash": chunk.content_hash,
                "metadata": chunk.metadata,
                "embedding": chunk.embedding,
                "created_at": chunk.created_at,
            }
            for chunk in chunks
        ]
        statement = insert(KnowledgeChunkRow).values(values).on_conflict_do_nothing()
        await self._session.execute(statement)

    async def delete_except(self, corpus: str, source_uri: str, keep: set[str]) -> int:
        result = await self._session.execute(
            sa.delete(KnowledgeChunkRow).where(
                _GLOBAL,
                KnowledgeChunkRow.corpus == corpus,
                KnowledgeChunkRow.source_uri == source_uri,
                KnowledgeChunkRow.content_hash.not_in(list(keep) or [""]),
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def missing_embeddings(self, limit: int) -> list[KnowledgeChunk]:
        rows = await self._session.scalars(
            sa.select(KnowledgeChunkRow).where(KnowledgeChunkRow.embedding.is_(None)).limit(limit)
        )
        return [knowledge_chunk_to_entity(row) for row in rows.all()]

    async def set_embeddings(self, vectors: dict[str, list[float]]) -> None:
        for chunk_id, vector in vectors.items():
            await self._session.execute(
                sa.update(KnowledgeChunkRow)
                .where(KnowledgeChunkRow.id == UUID(chunk_id))
                .values(embedding=vector)
            )

    async def keyword(self, query: str, *, limit: int) -> list[KnowledgeChunk]:
        tsquery = sa.func.websearch_to_tsquery("english", query)
        rank = sa.func.ts_rank_cd(TSV, tsquery)
        rows = await self._session.scalars(
            sa.select(KnowledgeChunkRow)
            .where(_GLOBAL, TSV.op("@@")(tsquery))
            .order_by(rank.desc(), KnowledgeChunkRow.id)
            .limit(limit)
        )
        found = [knowledge_chunk_to_entity(row) for row in rows.all()]
        if found:
            return found
        # websearch syntax ANDs every word; retry with any word (short natural questions)
        words = [word for word in query.replace("'", " ").split() if len(word) > 2][:12]  # noqa: PLR2004
        if not words:
            return []
        anyword = sa.func.to_tsquery("english", " | ".join(words))
        rows = await self._session.scalars(
            sa.select(KnowledgeChunkRow)
            .where(_GLOBAL, TSV.op("@@")(anyword))
            .order_by(sa.func.ts_rank_cd(TSV, anyword).desc(), KnowledgeChunkRow.id)
            .limit(limit)
        )
        return [knowledge_chunk_to_entity(row) for row in rows.all()]

    async def nearest(self, vector: list[float], *, limit: int) -> list[KnowledgeChunk]:
        distance = KnowledgeChunkRow.embedding.cosine_distance(vector)
        rows = await self._session.scalars(
            sa.select(KnowledgeChunkRow)
            .where(_GLOBAL, KnowledgeChunkRow.embedding.is_not(None))
            .order_by(distance)
            .limit(limit)
        )
        return [knowledge_chunk_to_entity(row) for row in rows.all()]


class LangChainEmbedder:
    """``Embedder`` over a LangChain ``Embeddings`` (the gateway's OpenAI-compatible endpoint)."""

    def __init__(self, embeddings: Embeddings) -> None:
        self._embeddings = embeddings

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embeddings.aembed_documents(texts)

    async def embed_query(self, text: str) -> list[float]:
        return await self._embeddings.aembed_query(text)


__all__ = ["LangChainEmbedder", "SqlKnowledgeStore"]
