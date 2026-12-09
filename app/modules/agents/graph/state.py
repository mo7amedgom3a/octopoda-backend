"""The checkpointed state of one run (JSON-serialisable; tools and models are not state).

Drafts are stored as plain dicts (``draft_to_state``) so a run that resumes after a worker crash or
an interrupt continues from exactly what the specialists already produced.
"""

from __future__ import annotations

import operator
from dataclasses import asdict
from typing import Annotated, Any, TypedDict

from app.modules.agents.application.skills.base import Draft


class RunState(TypedDict, total=False):
    request: dict[str, Any]  # agent, text, architecture, context, history
    lead: str  # the agent whose name goes on the proposal
    steps: list[str]  # specialists to run, in order
    pending: list[str]
    drafts: Annotated[list[dict[str, Any]], operator.add]
    ops: list[dict[str, Any]]  # what passed the reviewer gate
    approved: bool | None
    proposal_id: str | None
    report: dict[str, Any]
    sources: list[dict[str, Any]]
    reply: str
    next: str  # routing decision of the last node
    question: str | None  # what to ask the person (clarify interrupt)
    #: Requirements (``application.requirements.summary``): asked as choices before designing a
    #: workload, kept in the report and the session so later runs do not ask again.
    requirements: dict[str, Any] | None
    questionnaire: dict[str, Any] | None  # the pending ``choices`` interrupt payload
    round: int  # design round; Cheaper / More resilient at review starts the next one
    confirmed: bool  # the person chose "Create the proposal" at review
    repository: dict[str, Any] | None  # the inspected GitHub repo, read once per run
    placement_kinds: list[str]  # networked kinds the request adds (their placement is asked)
    placement_answers: dict[str, dict[str, str]]  # kind → {tier, access | inbound}
    after_sandbox: str  # where the gate was heading before the sandbox test (confirm/approve/finalize)
    sandbox_attempt: int  # sandbox tests of this design round (a failure is repaired ≤ 2 times)
    sync_redesigns: int  # redesigns because the head moved under the run and the change overlapped


def draft_to_state(draft: Draft) -> dict[str, Any]:
    data = asdict(draft)
    data["op_notes"] = [[index, note] for index, note in draft.op_notes.items()]
    return data


def draft_from_state(data: dict[str, Any]) -> Draft:
    values = dict(data)
    values["op_notes"] = {int(index): note for index, note in values.get("op_notes", [])}
    return Draft(**values)


__all__ = ["RunState", "draft_from_state", "draft_to_state"]
