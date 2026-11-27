"""ORM <-> domain mappers for agents. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``.

``KnowledgeChunk.metadata`` maps to ``KnowledgeChunkRow.metadata_`` (``metadata`` is reserved on
SQLAlchemy declarative classes), so it has explicit helpers.
"""

from typing import Any

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.agents.domain import entities as e
from app.modules.agents.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.AgentSession: m.AgentSessionRow,
    e.AgentMessage: m.AgentMessageRow,
    e.AgentRun: m.AgentRunRow,
    e.ToolCall: m.ToolCallRow,
    e.KnowledgeChunk: m.KnowledgeChunkRow,
}


def knowledge_chunk_to_row(chunk: e.KnowledgeChunk) -> m.KnowledgeChunkRow:
    values: dict[str, Any] = chunk.model_dump(mode="python")
    values["metadata_"] = values.pop("metadata")
    return m.KnowledgeChunkRow(**values)


def knowledge_chunk_to_entity(row: m.KnowledgeChunkRow) -> e.KnowledgeChunk:
    return e.KnowledgeChunk(
        id=row.id,
        org_id=row.org_id,
        corpus=row.corpus,
        source_uri=row.source_uri,
        service=row.service,
        region=row.region,
        content=row.content,
        metadata=row.metadata_,
        embedding=[float(x) for x in row.embedding],
        created_at=row.created_at,
    )


__all__ = [
    "ROW_FOR",
    "knowledge_chunk_to_entity",
    "knowledge_chunk_to_row",
    "to_entity",
    "to_row",
    "to_values",
]
