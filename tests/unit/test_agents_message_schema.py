"""``AgentMessageOut`` carries the pending interrupt, so a reloaded chat can answer it (M-FE-17)."""

from uuid import uuid4

from app.modules.agents.api.schemas import AgentMessageOut
from app.modules.agents.domain.entities import AgentMessage
from app.modules.agents.domain.value_objects import MessageRole

INTERRUPT = {"kind": "question", "prompt": "Which queue should it consume?", "options": []}


def _message(content: dict[str, object]) -> AgentMessage:
    return AgentMessage(
        org_id=uuid4(),
        session_id=uuid4(),
        seq=3,
        role=MessageRole.ASSISTANT,
        content=content,
    )


def test_message_out_exposes_a_pending_interrupt() -> None:
    out = AgentMessageOut.of(
        _message({"text": "Which queue?", "agent": "iac", "runId": "agr_x", "interrupt": INTERRUPT})
    )

    assert out.interrupt == INTERRUPT
    assert out.text == "Which queue?"


def test_message_out_has_no_interrupt_for_a_normal_reply() -> None:
    assert AgentMessageOut.of(_message({"text": "Done"})).interrupt is None


def test_message_out_ignores_a_malformed_interrupt() -> None:
    assert AgentMessageOut.of(_message({"text": "Hm", "interrupt": "not-a-dict"})).interrupt is None
