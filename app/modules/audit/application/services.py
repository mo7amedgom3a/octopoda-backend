"""Audit use cases: append (from every module, in the caller's transaction) and query.

``AuditService`` implements :class:`app.shared.audit.AuditTrail` structurally, so the composition
root hands the same object to warehouse, identity, terraform, evidence, mcp and agents. An append
shares the request's write session: if it fails, the action fails with it (fail closed).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import structlog

from app.core.errors import OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.audit.application.policy import ERROR_INVALID, require_audit_reader
from app.modules.audit.domain.entities import AuditEvent
from app.modules.audit.domain.redaction import redact
from app.modules.audit.domain.repositories import AuditFilter, AuditRepository
from app.shared.audit import AuditEntry
from app.shared.authz import ActorContext
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor


class InvalidAuditQueryError(OctopodaError):
    status_code = 422
    code = ERROR_INVALID


@dataclass(frozen=True, slots=True)
class AuditPage:
    data: tuple[AuditEvent, ...]
    next_cursor: str | None


class AuditService:
    def __init__(self, events: AuditRepository) -> None:
        self._events = events

    async def record(self, entry: AuditEntry) -> None:
        detail = dict(entry.detail)
        if entry.idempotency_key:
            if await self._events.exists_key(entry.org_id, entry.action.value, entry.idempotency_key):
                return
            detail["idempotencyKey"] = entry.idempotency_key
        detail["outcome"] = entry.outcome.value
        request_id = structlog.contextvars.get_contextvars().get("request_id")
        await self._events.append(
            AuditEvent(
                org_id=entry.org_id,
                actor_type=entry.actor.type,
                actor_id=entry.actor.id[:64],
                actor=entry.actor,
                action=entry.action.value,
                subject_type=entry.subject_type[:32],
                subject_id=entry.subject_id[:64],
                project_id=entry.project_id,
                architecture_id=entry.architecture_id,
                detail=redact(detail),
                request_id=str(request_id)[:64] if request_id else None,
            )
        )

    async def query(
        self, actor: ActorContext, flt: AuditFilter, *, cursor: str | None, limit: int | None
    ) -> AuditPage:
        require_audit_reader(actor)
        if actor.project_ids is not None and flt.project_id not in actor.project_ids:
            # A project-pinned token sees only its projects; without a filter it would see all.
            raise InvalidAuditQueryError("This token must filter by one of its projects")
        if flt.since and flt.until and flt.since >= flt.until:
            raise InvalidAuditQueryError("'from' must be before 'to'")
        size = clamp_limit(limit)
        rows = await self._events.find(actor.org_id, flt, after=_after(cursor), limit=size + 1)
        page, more = rows[:size], len(rows) > size
        next_cursor = (
            encode_cursor(page[-1].occurred_at, encode(IdPrefix.AUDIT_EVENT, page[-1].id))
            if more and page
            else None
        )
        return AuditPage(data=tuple(page), next_cursor=next_cursor)


def _after(cursor: str | None) -> CursorKey | None:
    if not cursor:
        return None
    try:
        moment, public = decode_cursor(cursor)
        return moment, decode(public, IdPrefix.AUDIT_EVENT)
    except ValueError as exc:
        raise InvalidAuditQueryError("Malformed cursor") from exc


def decode_project(public: str | None) -> UUID | None:
    if not public:
        return None
    try:
        return decode(public, IdPrefix.PROJECT)
    except ValueError as exc:
        raise InvalidAuditQueryError("Malformed projectId") from exc


__all__ = ["AuditPage", "AuditService", "InvalidAuditQueryError", "decode_project"]
