"""agents module: hybrid search over ``agents.knowledge_chunks`` (A-RAG-02/03).

- ``title`` and ``content_hash``: a chunk is identified by (org, corpus, source, hash), so a
  re-ingest is idempotent and only changed chunks are embedded again;
- an expression GIN index over the weighted ``tsvector`` of title (A) and content (B): the keyword
  half of the hybrid search (the backend computes the same expression in its query; no generated
  column, the database stores data only);
- ``embedding`` becomes nullable: chunks are searchable by keyword before an embeddings model is
  configured, and gain the vector half once one is.

Revision ID: 0012_agent_knowledge_search
Revises: 0011_agent_llm_calls
Create Date: 2026-12-02 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_agent_knowledge_search"
down_revision: str | None = "0011_agent_llm_calls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Keep in sync with ``agents.infrastructure.knowledge.TSV``.
TSV = (
    "setweight(to_tsvector('english'::regconfig, coalesce(title, '')), 'A') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(content, '')), 'B')"
)


def upgrade() -> None:
    for column in (sa.Column("title", sa.Text()), sa.Column("content_hash", sa.String(64))):
        op.add_column("knowledge_chunks", column, schema="agents")
    op.execute(
        "UPDATE agents.knowledge_chunks SET title = '', content_hash = md5(corpus || source_uri || content)"
    )
    op.alter_column("knowledge_chunks", "title", nullable=False, schema="agents")
    op.alter_column("knowledge_chunks", "content_hash", nullable=False, schema="agents")
    op.alter_column("knowledge_chunks", "embedding", nullable=True, schema="agents")
    op.execute(f"CREATE INDEX ix_knowledge_chunks_tsv ON agents.knowledge_chunks USING gin (({TSV}))")
    op.execute(
        "CREATE UNIQUE INDEX uq_knowledge_chunks_org_id_corpus_source_uri_content_hash "
        "ON agents.knowledge_chunks (org_id, corpus, source_uri, content_hash) NULLS NOT DISTINCT"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS agents.uq_knowledge_chunks_org_id_corpus_source_uri_content_hash")
    op.execute("DROP INDEX IF EXISTS agents.ix_knowledge_chunks_tsv")
    op.execute("DELETE FROM agents.knowledge_chunks WHERE embedding IS NULL")
    op.alter_column("knowledge_chunks", "embedding", nullable=False, schema="agents")
    op.drop_column("knowledge_chunks", "content_hash", schema="agents")
    op.drop_column("knowledge_chunks", "title", schema="agents")
