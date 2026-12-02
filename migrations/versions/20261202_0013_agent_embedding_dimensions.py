"""agents module: the embedding vector width follows the reachable model (1024).

The 2 Dec gateway account serves ``workers-ai/@cf/baai/bge-m3`` (1024 dims) but not
``openai/text-embedding-3-small`` (402), so the knowledge column moves from 1536 to 1024. Existing
vectors are cleared first: the corpus is re-ingested idempotently, and chunks are searchable by
keyword until then.

Revision ID: 0013_agent_embedding_dimensions
Revises: 0012_agent_knowledge_search
Create Date: 2026-12-02 15:30:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013_agent_embedding_dimensions"
down_revision: str | None = "0012_agent_knowledge_search"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS agents.ix_knowledge_chunks_embedding")
    op.execute("UPDATE agents.knowledge_chunks SET embedding = NULL")
    op.execute("ALTER TABLE agents.knowledge_chunks ALTER COLUMN embedding TYPE vector(1024)")
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_embedding ON agents.knowledge_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS agents.ix_knowledge_chunks_embedding")
    op.execute("UPDATE agents.knowledge_chunks SET embedding = NULL")
    op.execute("ALTER TABLE agents.knowledge_chunks ALTER COLUMN embedding TYPE vector(1536)")
    op.execute(
        "CREATE INDEX ix_knowledge_chunks_embedding ON agents.knowledge_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )
