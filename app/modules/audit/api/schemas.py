"""Audit API schemas (camelCase, public ids)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.audit.domain.entities import AuditEvent


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ActorOut(ApiModel):
    type: str
    id: str
    name: str | None = None
    client: str | None = None


class AuditEventOut(ApiModel):
    id: str
    occurred_at: datetime
    action: str
    outcome: str | None
    actor: ActorOut
    subject_type: str
    subject_id: str
    project_id: str | None
    architecture_id: str | None
    request_id: str | None
    detail: dict[str, Any]

    @classmethod
    def of(cls, event: AuditEvent) -> AuditEventOut:
        detail = dict(event.detail or {})
        return cls(
            id=encode(IdPrefix.AUDIT_EVENT, event.id),
            occurred_at=event.occurred_at,
            action=event.action,
            outcome=detail.pop("outcome", None),
            actor=ActorOut(
                type=event.actor.type.value,
                id=event.actor.id,
                name=event.actor.name,
                client=event.actor.client,
            ),
            subject_type=event.subject_type,
            subject_id=event.subject_id,
            project_id=encode(IdPrefix.PROJECT, event.project_id) if event.project_id else None,
            architecture_id=(
                encode(IdPrefix.ARCHITECTURE, event.architecture_id) if event.architecture_id else None
            ),
            request_id=event.request_id,
            detail=detail,
        )


class AuditPageOut(ApiModel):
    data: list[AuditEventOut]
    next_cursor: str | None
