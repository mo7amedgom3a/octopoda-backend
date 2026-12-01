"""Audit: redaction, append (idempotency, request id, outcome) and query authorization."""

from typing import Any
from uuid import UUID, uuid4

import pytest
import structlog

from app.core.errors import ForbiddenError
from app.modules.audit.application.services import AuditService, InvalidAuditQueryError
from app.modules.audit.domain.entities import AuditEvent
from app.modules.audit.domain.redaction import MAX_BYTES, MAX_STRING, REDACTED, redact
from app.modules.audit.domain.repositories import AuditFilter
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome
from app.shared.authz import ActorContext, Role, Scope
from app.shared.pagination import CursorKey
from app.shared.vocabulary import ActorRef, ActorType

ORG = uuid4()
ACTOR = ActorRef(type=ActorType.USER, id="usr_01", name="Ada")


# --- redaction -------------------------------------------------------------------------------


def test_secret_keys_are_masked_at_any_depth() -> None:
    detail = {
        "password": "hunter2",
        "nested": {"apiKey": "k", "Authorization": "Bearer x", "fine": 1},
        "list": [{"client_secret": "s"}],
    }
    assert redact(detail) == {
        "password": REDACTED,
        "nested": {"apiKey": REDACTED, "Authorization": REDACTED, "fine": 1},
        "list": [{"client_secret": REDACTED}],
    }


@pytest.mark.parametrize(
    "value",
    ["oct_abcd1234_SECRETsecret", "Bearer eyJhbGciOi", "AKIAABCDEFGHIJKLMNOP", "-----BEGIN PRIVATE KEY-----"],
)
def test_credential_looking_values_are_masked(value: str) -> None:
    assert redact({"note": value}) == {"note": REDACTED}


def test_long_strings_are_truncated_and_documents_capped() -> None:
    assert len(redact({"s": "x" * 5000})["s"]) == MAX_STRING + 1
    huge = {f"k{i}": "y" * 400 for i in range(40)}
    capped = redact(huge)
    assert capped["truncated"] is True
    assert len(str(capped).encode()) < MAX_BYTES


def test_empty_detail() -> None:
    assert redact(None) == {}


# --- service ---------------------------------------------------------------------------------


class MemoryAudit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def append(self, event: AuditEvent) -> None:
        self.events.append(event)

    async def exists_key(self, org_id: UUID, action: str, idempotency_key: str) -> bool:
        return any(
            e.org_id == org_id
            and e.action == action
            and (e.detail or {}).get("idempotencyKey") == idempotency_key
            for e in self.events
        )

    async def find(
        self, org_id: UUID, flt: AuditFilter, *, after: CursorKey | None, limit: int
    ) -> list[AuditEvent]:
        rows = [
            e for e in self.events if e.org_id == org_id and (flt.action is None or e.action == flt.action)
        ]
        rows.sort(key=lambda e: (e.occurred_at, e.id), reverse=True)
        if after is not None:
            rows = [e for e in rows if (e.occurred_at, e.id) < after]
        return rows[:limit]


def entry(**kw: Any) -> AuditEntry:
    base: dict[str, Any] = {
        "org_id": ORG,
        "actor": ACTOR,
        "action": AuditAction.TOKEN_CREATED,
        "subject_type": "token",
        "subject_id": "tok_01",
    }
    return AuditEntry(**{**base, **kw})


def actor(
    role: Role | None = Role.ADMIN,
    scopes: frozenset[str] = frozenset(),
    project_ids: list[UUID] | None = None,
) -> ActorContext:
    return ActorContext(
        actor=ACTOR,
        org_id=ORG,
        org_slug="acme",
        role=role,
        scopes=scopes,
        project_ids=project_ids,
        token_id=None,
    )


async def test_record_stores_outcome_request_id_and_redacted_detail() -> None:
    repo = MemoryAudit()
    structlog.contextvars.bind_contextvars(request_id="req_test123")
    try:
        await AuditService(repo).record(
            entry(outcome=AuditOutcome.FAILURE, detail={"token": "oct_a_b", "name": "ci"})
        )
    finally:
        structlog.contextvars.clear_contextvars()
    (event,) = repo.events
    assert event.request_id == "req_test123"
    assert event.detail == {"token": REDACTED, "name": "ci", "outcome": "failure"}
    assert (event.actor_type, event.actor_id, event.action) == (ActorType.USER, "usr_01", "token.created")


async def test_idempotency_key_dedupes_appends() -> None:
    repo = MemoryAudit()
    service = AuditService(repo)
    await service.record(entry(idempotency_key="mcp-call-1"))
    await service.record(entry(idempotency_key="mcp-call-1"))
    await service.record(entry(idempotency_key="mcp-call-2"))
    assert len(repo.events) == 2


async def test_query_pages_newest_first() -> None:
    repo = MemoryAudit()
    service = AuditService(repo)
    for index in range(3):
        await service.record(entry(subject_id=f"tok_{index}"))
    first = await service.query(actor(), AuditFilter(), cursor=None, limit=2)
    assert [e.subject_id for e in first.data] == ["tok_2", "tok_1"]
    assert first.next_cursor is not None
    second = await service.query(actor(), AuditFilter(), cursor=first.next_cursor, limit=2)
    assert [e.subject_id for e in second.data] == ["tok_0"]
    assert second.next_cursor is None


async def test_engineers_cannot_read_the_audit_log() -> None:
    with pytest.raises(ForbiddenError):
        await AuditService(MemoryAudit()).query(actor(Role.ENGINEER), AuditFilter(), cursor=None, limit=None)


async def test_tokens_need_the_admin_scope() -> None:
    service = AuditService(MemoryAudit())
    with pytest.raises(ForbiddenError):
        await service.query(
            actor(None, frozenset({Scope.ARCH_READ.value})), AuditFilter(), cursor=None, limit=None
        )
    page = await service.query(
        actor(None, frozenset({Scope.ADMIN.value})), AuditFilter(), cursor=None, limit=None
    )
    assert page.data == ()


async def test_project_pinned_tokens_must_filter_by_their_project() -> None:
    project = uuid4()
    pinned = actor(None, frozenset({Scope.ADMIN.value}), [project])
    service = AuditService(MemoryAudit())
    with pytest.raises(InvalidAuditQueryError):
        await service.query(pinned, AuditFilter(), cursor=None, limit=None)
    await service.query(pinned, AuditFilter(project_id=project), cursor=None, limit=None)


async def test_bad_cursor_and_range() -> None:
    service = AuditService(MemoryAudit())
    with pytest.raises(InvalidAuditQueryError):
        await service.query(actor(), AuditFilter(), cursor="nope", limit=None)
    from datetime import UTC, datetime  # noqa: PLC0415

    moment = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(InvalidAuditQueryError):
        await service.query(actor(), AuditFilter(since=moment, until=moment), cursor=None, limit=None)
