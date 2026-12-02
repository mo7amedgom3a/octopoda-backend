"""RAG for ``search_knowledge`` (A-RAG-01…05): chunking, idempotent ingestion, hybrid retrieval.

- **Chunking** is heading-aware: Markdown sections stay whole up to ~800 tokens (``MAX_CHARS``);
  longer sections split on paragraphs with a small overlap. Each chunk keeps its section path as
  title, so a passage can be cited.
- **Ingestion** is idempotent per source: chunks are keyed by a content hash, unchanged chunks are
  not embedded again, and chunks that disappeared from a source are deleted.
- **Retrieval** is hybrid: Postgres full-text rank and pgvector cosine similarity, fused with
  reciprocal rank fusion. Without an embeddings model it is keyword-only; with an empty corpus it
  falls back to the small static corpus, so the tool always answers.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from app.modules.agents.domain.entities import KnowledgeChunk
from app.modules.agents.ports.outbound import JsonDict, KnowledgeBackend

MAX_CHARS = 3_200  # ~800 tokens
OVERLAP_CHARS = 200
RRF_K = 60
CANDIDATES = 20
SNIPPET_CHARS = 600
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*$")


@dataclass(frozen=True, slots=True)
class KnowledgeSource:
    corpus: str  # 'aws' | 'well-architected' | 'octopoda' | 'catalog'
    uri: str  # citation URL (or a stable internal URI)
    title: str
    text: str  # Markdown or plain text
    service: str | None = None


@dataclass(frozen=True, slots=True)
class Passage:
    title: str
    content: str


@dataclass(slots=True)
class IngestStats:
    sources: int = 0
    chunks: int = 0
    added: int = 0
    removed: int = 0
    embedded: int = 0
    failed: list[str] = field(default_factory=list)

    def to_dict(self) -> JsonDict:
        return {
            "sources": self.sources,
            "chunks": self.chunks,
            "added": self.added,
            "removed": self.removed,
            "embedded": self.embedded,
            "failed": self.failed[:20],
        }


class KnowledgeStore(Protocol):
    async def hashes(self, corpus: str, source_uri: str) -> set[str]: ...

    async def insert(self, chunks: Sequence[KnowledgeChunk]) -> None: ...

    async def delete_except(self, corpus: str, source_uri: str, keep: set[str]) -> int: ...

    async def missing_embeddings(self, limit: int) -> list[KnowledgeChunk]: ...

    async def set_embeddings(self, vectors: dict[str, list[float]]) -> None:
        """``{chunk id: vector}``."""
        ...

    async def keyword(self, query: str, *, limit: int) -> list[KnowledgeChunk]: ...

    async def nearest(self, vector: list[float], *, limit: int) -> list[KnowledgeChunk]: ...


class Embedder(Protocol):
    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


def chunk_text(title: str, text: str, *, max_chars: int = MAX_CHARS) -> list[Passage]:
    """Split Markdown by headings; keep sections whole when they fit."""
    sections: list[tuple[list[str], list[str]]] = []
    path: list[str] = [title]
    body: list[str] = []
    for line in text.splitlines():
        if match := _HEADING.match(line):
            if any(item.strip() for item in body):
                sections.append((list(path), body))
            depth = len(match.group(1))
            path = [title, *path[1:depth], match.group(2).strip()]
            body = []
        else:
            body.append(line)
    if any(item.strip() for item in body):
        sections.append((list(path), body))
    passages: list[Passage] = []
    for heading, lines in sections:
        name = " / ".join(dict.fromkeys(item for item in heading if item))
        content = "\n".join(lines).strip()
        passages += [Passage(name, piece) for piece in _split(content, max_chars)]
    return passages


def _split(content: str, max_chars: int) -> list[str]:
    if len(content) <= max_chars:
        return [content] if content else []
    pieces: list[str] = []
    current = ""
    for block in re.split(r"\n\s*\n", content):
        text = block
        if len(current) + len(text) + 2 > max_chars and current:
            pieces.append(current.strip())
            current = current[-OVERLAP_CHARS:] + "\n\n"
        while len(text) > max_chars:
            pieces.append(text[:max_chars])
            text = text[max_chars - OVERLAP_CHARS :]
        current += text + "\n\n"
    if current.strip():
        pieces.append(current.strip())
    return pieces


def content_hash(title: str, content: str) -> str:
    return hashlib.sha256(f"{title}\n{content}".encode()).hexdigest()


class KnowledgeIngestor:
    #: Workers AI bge-m3 accepts ~60k tokens per request; 8 chunks stay well under it.
    def __init__(self, store: KnowledgeStore, embedder: Embedder | None, *, batch: int = 8) -> None:
        self._store = store
        self._embedder = embedder
        self._batch = batch

    async def ingest(self, sources: Sequence[KnowledgeSource]) -> IngestStats:
        stats = IngestStats()
        for source in sources:
            stats.sources += 1
            passages = chunk_text(source.title, source.text)
            stats.chunks += len(passages)
            existing = await self._store.hashes(source.corpus, source.uri)
            fresh: dict[str, KnowledgeChunk] = {}
            for passage in passages:
                digest = content_hash(passage.title, passage.content)
                if digest in existing or digest in fresh:
                    continue
                fresh[digest] = KnowledgeChunk(
                    corpus=source.corpus,
                    source_uri=source.uri,
                    title=passage.title,
                    service=source.service,
                    content=passage.content,
                    content_hash=digest,
                    metadata={"source": source.title},
                )
            keep = {content_hash(passage.title, passage.content) for passage in passages}
            stats.removed += await self._store.delete_except(source.corpus, source.uri, keep)
            if fresh:
                await self._store.insert(list(fresh.values()))
                stats.added += len(fresh)
        stats.embedded = await self.embed_missing()
        return stats

    async def embed_missing(self, *, limit: int = 2_000) -> int:
        """Embed chunks that have no vector yet (new chunks, or a model configured later)."""
        if self._embedder is None:
            return 0
        done = 0
        pending = await self._store.missing_embeddings(limit)
        for start in range(0, len(pending), self._batch):
            batch = pending[start : start + self._batch]
            vectors = await self._embedder.embed_documents(
                [f"{item.title}\n{item.content}" for item in batch]
            )
            await self._store.set_embeddings(
                {str(item.id): vector for item, vector in zip(batch, vectors, strict=True)}
            )
            done += len(batch)
        return done


class HybridKnowledge:
    """``KnowledgeBackend``: keyword ⊕ vector with reciprocal rank fusion, then a fallback."""

    def __init__(
        self, store: KnowledgeStore, embedder: Embedder | None, *, fallback: KnowledgeBackend | None = None
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._fallback = fallback

    async def search(self, query: str, *, limit: int) -> list[JsonDict]:
        query = query.strip()[:500]
        if not query:
            return []
        rankings = [await self._store.keyword(query, limit=CANDIDATES)]
        if self._embedder is not None:
            try:
                vector = await self._embedder.embed_query(query)
            except Exception:  # noqa: BLE001 - keyword results still answer
                vector = None
            if vector is not None:
                rankings.append(await self._store.nearest(vector, limit=CANDIDATES))
        fused = fuse(rankings)
        if not fused and self._fallback is not None:
            return await self._fallback.search(query, limit=limit)
        return [
            {
                "title": chunk.title,
                "url": chunk.source_uri,
                "snippet": chunk.content[:SNIPPET_CHARS],
                "score": round(score, 4),
                "corpus": chunk.corpus,
            }
            for chunk, score in fused[:limit]
        ]


def fuse(rankings: Sequence[Sequence[KnowledgeChunk]]) -> list[tuple[KnowledgeChunk, float]]:
    scores: dict[str, float] = {}
    chunks: dict[str, KnowledgeChunk] = {}
    for ranking in rankings:
        for rank, chunk in enumerate(ranking, start=1):
            key = str(chunk.id)
            chunks[key] = chunk
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
    ordered = sorted(scores, key=lambda key: -scores[key])
    return [(chunks[key], scores[key]) for key in ordered]


__all__ = [
    "Embedder",
    "HybridKnowledge",
    "IngestStats",
    "KnowledgeIngestor",
    "KnowledgeSource",
    "KnowledgeStore",
    "Passage",
    "chunk_text",
    "content_hash",
    "fuse",
]
