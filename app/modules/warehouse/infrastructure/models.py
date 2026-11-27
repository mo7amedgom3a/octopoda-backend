"""Warehouse tables (Postgres schema ``warehouse``). Only the change-set pipeline writes here."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, SoftDeleteMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, TEXT_ARRAY, UUID_ARRAY, index, str_enum
from app.modules.warehouse.domain.value_objects import (
    ChangeOrigin,
    ChangeSetStatus,
    ConflictStatus,
    ConflictType,
    GraphSubject,
    Lifecycle,
    ProposalStatus,
    Resolution,
)
from app.shared.vocabulary import ActorType, Authority, Intent

SCHEMA = "warehouse"
_LIVE = sa.text("deleted_at IS NULL")


class GraphHeadRow(Base):
    __tablename__ = "graph_heads"
    __table_args__ = (index("graph_heads", "org_id"), {"schema": SCHEMA})

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    org_id: Mapped[UUID] = mapped_column(sa.Uuid())
    revision: Mapped[int] = mapped_column(sa.BigInteger())
    graph_hash: Mapped[str | None] = mapped_column(sa.String(64))
    requirements: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    variables: Mapped[dict[str, Any]] = mapped_column(JSONB)
    last_change_set_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class ComponentRow(IdMixin, TenantMixin, TimestampsMixin, SoftDeleteMixin, Base):
    __tablename__ = "components"
    __table_args__ = (
        index("components", "architecture_id", "handle", unique=True, postgresql_where=_LIVE),
        index("components", "org_id", "architecture_id"),
        index("components", "org_id", "canonical_kind_id"),
        index("components", "org_id", "resource_type_key"),
        index("components", "architecture_id", "parent_id"),
        index("components", "architecture_id", "owned_by_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    handle: Mapped[str] = mapped_column(sa.String(128))
    name: Mapped[str] = mapped_column(sa.Text())
    canonical_kind_id: Mapped[str | None] = mapped_column(sa.String(64))
    resource_type_key: Mapped[str] = mapped_column(sa.String(128))
    resource_type_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    schema_version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    kind_version: Mapped[int] = mapped_column(sa.Integer())
    category: Mapped[str | None] = mapped_column(sa.String(64))
    parent_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    owned_by_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    overrides: Mapped[dict[str, Any]] = mapped_column(JSONB)
    injected: Mapped[dict[str, Any]] = mapped_column(JSONB)
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB)
    ownership: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    source_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    extensions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    lifecycle: Mapped[Lifecycle] = mapped_column(str_enum(Lifecycle))
    current_revision_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    created_revision: Mapped[int] = mapped_column(sa.BigInteger())
    updated_revision: Mapped[int] = mapped_column(sa.BigInteger())


class ConnectionRow(IdMixin, TenantMixin, TimestampsMixin, SoftDeleteMixin, Base):
    __tablename__ = "connections"
    __table_args__ = (
        index("connections", "org_id", "architecture_id"),
        index("connections", "architecture_id", "from_component_id"),
        index("connections", "architecture_id", "to_component_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    from_component_id: Mapped[UUID] = mapped_column(sa.Uuid())
    to_component_id: Mapped[UUID] = mapped_column(sa.Uuid())
    intent: Mapped[Intent] = mapped_column(str_enum(Intent))
    protocol: Mapped[str | None] = mapped_column(sa.String(32))
    port: Mapped[int | None] = mapped_column(sa.Integer())
    actions: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    generates: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    lifecycle: Mapped[Lifecycle] = mapped_column(str_enum(Lifecycle))
    current_revision_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    created_revision: Mapped[int] = mapped_column(sa.BigInteger())
    updated_revision: Mapped[int] = mapped_column(sa.BigInteger())


class ComponentRevisionRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "component_revisions"
    __table_args__ = (
        index("component_revisions", "architecture_id", "content_hash", unique=True),
        index("component_revisions", "org_id", "subject_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    subject_id: Mapped[UUID] = mapped_column(sa.Uuid())
    content_hash: Mapped[bytes] = mapped_column(sa.LargeBinary())
    document: Mapped[dict[str, Any]] = mapped_column(JSONB)
    schema_version: Mapped[str] = mapped_column(sa.String(16))


class ConnectionRevisionRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "connection_revisions"
    __table_args__ = (
        index("connection_revisions", "architecture_id", "content_hash", unique=True),
        index("connection_revisions", "org_id", "subject_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    subject_id: Mapped[UUID] = mapped_column(sa.Uuid())
    content_hash: Mapped[bytes] = mapped_column(sa.LargeBinary())
    document: Mapped[dict[str, Any]] = mapped_column(JSONB)
    schema_version: Mapped[str] = mapped_column(sa.String(16))


class ProvenanceRow(IdMixin, TenantMixin, Base):
    __tablename__ = "provenance"
    __table_args__ = (
        index("provenance", "subject_id", "path", unique=True),
        index("provenance", "org_id", "architecture_id"),
        index("provenance", "change_set_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    subject_type: Mapped[GraphSubject] = mapped_column(str_enum(GraphSubject))
    subject_id: Mapped[UUID] = mapped_column(sa.Uuid())
    path: Mapped[str] = mapped_column(sa.Text())
    authority: Mapped[Authority] = mapped_column(str_enum(Authority))
    source: Mapped[str] = mapped_column(sa.String(64))
    ref: Mapped[str | None] = mapped_column(sa.Text())
    change_set_id: Mapped[UUID] = mapped_column(sa.Uuid())
    revision: Mapped[int] = mapped_column(sa.BigInteger())
    actor: Mapped[dict[str, Any]] = mapped_column(JSONB)
    recorded_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class RevisionRow(Base):
    """Append-only change log keyed by (architecture_id, revision)."""

    __tablename__ = "revisions"
    __table_args__ = (
        index("revisions", "org_id", "architecture_id"),
        index("revisions", "change_set_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    revision: Mapped[int] = mapped_column(sa.BigInteger(), primary_key=True)
    org_id: Mapped[UUID] = mapped_column(sa.Uuid())
    change_set_id: Mapped[UUID] = mapped_column(sa.Uuid())
    ops: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    changed_component_ids: Mapped[list[UUID]] = mapped_column(UUID_ARRAY)
    changed_connection_ids: Mapped[list[UUID]] = mapped_column(UUID_ARRAY)
    actor: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source: Mapped[dict[str, Any]] = mapped_column(JSONB)
    graph_hash: Mapped[str | None] = mapped_column(sa.String(64))
    applied_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class ChangeSetRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "change_sets"
    __table_args__ = (
        index("change_sets", "org_id", "idempotency_key", unique=True),
        index("change_sets", "org_id", "architecture_id", "status"),
        index("change_sets", "architecture_id", "base_revision"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    base_revision: Mapped[int] = mapped_column(sa.BigInteger())
    applied_revision: Mapped[int | None] = mapped_column(sa.BigInteger())
    origin: Mapped[ChangeOrigin] = mapped_column(str_enum(ChangeOrigin))
    actor_type: Mapped[ActorType] = mapped_column(str_enum(ActorType))
    actor_id: Mapped[str] = mapped_column(sa.String(64))
    actor: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(sa.String(255))
    ops: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    status: Mapped[ChangeSetStatus] = mapped_column(str_enum(ChangeSetStatus))
    approval_required: Mapped[bool] = mapped_column(sa.Boolean())
    approved_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    approved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    rebaseable: Mapped[bool] = mapped_column(sa.Boolean())
    auto_apply: Mapped[bool] = mapped_column(sa.Boolean())
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    conflict_paths: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    rejection_reason: Mapped[str | None] = mapped_column(sa.Text())
    superseded_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    validated_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class ProposalRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "proposals"
    __table_args__ = (
        index("proposals", "org_id", "architecture_id", "status"),
        index("proposals", "change_set_id", unique=True),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    change_set_id: Mapped[UUID] = mapped_column(sa.Uuid())
    title: Mapped[str] = mapped_column(sa.Text())
    rationale: Mapped[str | None] = mapped_column(sa.Text())
    created_by: Mapped[dict[str, Any]] = mapped_column(JSONB)
    client: Mapped[str | None] = mapped_column(sa.String(64))
    status: Mapped[ProposalStatus] = mapped_column(str_enum(ProposalStatus))
    diff: Mapped[dict[str, Any]] = mapped_column(JSONB)
    impact: Mapped[dict[str, Any]] = mapped_column(JSONB)
    estimate_delta_cents: Mapped[int | None] = mapped_column(sa.BigInteger())
    findings_delta: Mapped[int | None] = mapped_column(sa.Integer())
    decided_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    decided_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    decision_reason: Mapped[str | None] = mapped_column(sa.Text())
    expires_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class ConflictRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "conflicts"
    __table_args__ = (
        index("conflicts", "org_id", "architecture_id", "status"),
        index("conflicts", "change_set_id"),
        index("conflicts", "subject_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    change_set_id: Mapped[UUID] = mapped_column(sa.Uuid())
    subject_type: Mapped[GraphSubject] = mapped_column(str_enum(GraphSubject))
    subject_id: Mapped[UUID] = mapped_column(sa.Uuid())
    path: Mapped[str] = mapped_column(sa.Text())
    conflict_type: Mapped[ConflictType] = mapped_column(str_enum(ConflictType))
    ours: Mapped[dict[str, Any]] = mapped_column(JSONB)
    theirs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[ConflictStatus] = mapped_column(str_enum(ConflictStatus))
    resolution: Mapped[Resolution | None] = mapped_column(str_enum(Resolution))
    resolved_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    resolved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    resolution_change_set_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    expires_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
