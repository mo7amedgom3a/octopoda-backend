"""The nodes of the agent graph. Each one thinks with a model and acts through the deterministic
skills, so a node always produces a result (the skills are the fallback when the model is not
configured, fails, returns invalid JSON or the run is out of budget).

Flow (``runtime.build_graph``)::

    route ─┬─ chat ──────────────────────────────────────────────► END   (A2, tool loop)
           ├─ review_only ───────────────────────────────────────► END   (A6 on a proposal)
           ├─ clarify ─► route                                          (interrupt: a question)
           └─ delegate ⟲ (one specialist per step) ─► gate ─┬─ approve ─┐  (interrupt: removals)
                                                             └──────────┴─► finalize ─► summarize ─► END

Only ``finalize`` writes (``propose_changes``, once). Interrupts live in their own tiny nodes
because LangGraph re-runs an interrupted node from its start on resume.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.types import interrupt

from app.modules.agents.application.catalog import AGENT_SPECS, NAMES, SPECIALISTS, proposal_title, route
from app.modules.agents.application.skills import (
    advisor,
    classifier,
    cost,
    iac,
    removal,
    reviewer,
    security,
)
from app.modules.agents.application.skills.answers import describe, outcome_block, summary_text
from app.modules.agents.application.skills.base import Draft, SkillContext
from app.modules.agents.application.skills.iac import Decl, Edge
from app.modules.agents.application.skills.intent import Intent, parse
from app.modules.agents.graph.context import (
    MAX_CATALOG_BYTES,
    fence_facts,
    fence_text,
    fence_tool,
    history_messages,
    history_text,
    tool_schemas,
)
from app.modules.agents.graph.models import Thinker, text_of
from app.modules.agents.graph.prompts import PROMPT_VERSION, prompt
from app.modules.agents.graph.schemas import Classifications, OctoDraft, Route, Selection
from app.modules.agents.graph.state import RunState, draft_from_state, draft_to_state
from app.modules.agents.ports.outbound import AgentRequest, AgentTools, JsonDict, RunEmitter

TOOLS_OF = {spec.kind: spec.tools for spec in AGENT_SPECS}
MAX_GRAPH_LINES = 120


@dataclass(slots=True)
class RunDeps:
    """Per-run collaborators (not state): the tools, the stream, the models and the skill context."""

    request: AgentRequest
    tools: AgentTools
    emit: RunEmitter
    thinker: Thinker
    interrupts: bool  # a checkpointer is attached, so the graph may stop and resume
    max_tool_steps: int = 6
    sandbox_verify: bool = False  # verify the proposal in the sandbox after creating it
    specialists: dict[str, Callable[[RunDeps, Intent], Awaitable[Draft]]] | None = None
    ctx: SkillContext = field(init=False)

    def __post_init__(self) -> None:
        self.ctx = SkillContext(request=self.request, tools=self.tools, emit=self.emit)


# --- state <-> skill context ---------------------------------------------------------------------


def _enter(deps: RunDeps, state: RunState) -> SkillContext:
    ctx = deps.ctx
    ctx.report = dict(state.get("report") or {})
    ctx.reply = [state.get("reply") or ""]
    ctx.sources = list(state.get("sources") or [])
    return ctx


def _leave(deps: RunDeps, **update: Any) -> dict[str, Any]:
    ctx = deps.ctx
    return {"report": ctx.report, "reply": "".join(ctx.reply), "sources": ctx.sources, **update}


def _text(state: RunState) -> str:
    return str(state["request"]["text"])


async def _speak(deps: RunDeps, text: str) -> None:
    """Stream a model chunk to the studio and keep it for the final message."""
    await deps.emit.token(text)
    deps.ctx.reply.append(text)


async def _graph_outline(ctx: SkillContext) -> str:
    graph = await ctx.graph()
    lines = [
        f"{item['handle']} ({item['kind']})"
        for item in graph.get("components", [])
        if not item.get("ownedById")
    ]
    extra = f"\n… and {len(lines) - MAX_GRAPH_LINES} more" if len(lines) > MAX_GRAPH_LINES else ""
    return f"revision {graph.get('revision', 0)}\n" + "\n".join(lines[:MAX_GRAPH_LINES]) + extra


# --- route / clarify -----------------------------------------------------------------------------


async def route_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    request = state["request"]
    agent, text = request["agent"], _text(state)
    ctx.report.setdefault("promptVersion", PROMPT_VERSION)
    if agent == "reviewer":
        return _leave(deps, lead="reviewer", next="review_only")
    if agent not in {"chat", "planner"}:
        steps = [agent]
        await ctx.step("plan", agent, steps=steps)
        ctx.report["plan"] = steps
        return _leave(deps, lead=agent, steps=steps, pending=steps, next="delegate")

    intent = parse(text)
    change, steps, question = intent.change and not intent.question, route(intent), None
    decision = await deps.thinker.structured(
        Route,
        agent=agent,
        node="route",
        system=prompt("router"),
        user="\n\n".join(
            part
            for part in (
                fence_text(await _graph_outline(ctx), label="architecture"),
                fence_text(history_text(request.get("history") or []), label="conversation")
                if request.get("history")
                else "",
                f"Latest message:\n{text}",
            )
            if part
        ),
    )
    if decision is not None:
        change = decision.change
        steps = list(dict.fromkeys(decision.steps)) or (route(intent) if change else [])
        question = decision.question if not state.get("report", {}).get("clarified") else None
        ctx.report["routing"] = decision.rationale[:300]
    # An explicit removal is not a design task: never let the adding model handle it (removal.py).
    if agent == "planner":
        change = True  # the planner always plans; a question still gets an answer below
        steps = steps or route(intent)
    if change and agent in {"chat", "planner"} and (target := await removal.detect(ctx)) is not None:
        steps, question = ["iac"], None
        ctx.report["routing"] = f"Explicit removal of `{target['handle']}`."
    if question and change:
        if deps.interrupts:
            return _leave(deps, next="clarify", pending=[], steps=[], question=question)
        await ctx.say(question)
        return _leave(deps, lead=agent, next="end")
    if not change:
        return _leave(deps, lead="chat", next="chat")
    if agent == "chat":
        await ctx.step("handoff", "chat", to="planner")
        await ctx.say("That is a change request, so I am handing it to the planner.\n\n")
    await ctx.step("plan", "planner", steps=steps)
    await ctx.say("Plan: " + " → ".join(NAMES[step] for step in steps) + " → Reviewer.\n\n")
    ctx.report["plan"] = steps
    return _leave(deps, lead="planner", steps=steps, pending=steps, next="delegate")


async def clarify_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    question = str(state.get("question") or "Could you clarify the request?")
    answer = interrupt({"kind": "question", "prompt": question, "options": []})
    text = f"{_text(state)}\n\nClarification — {question}\n{_answer_text(answer)}"
    report = {**(state.get("report") or {}), "clarified": True}
    return {"request": {**state["request"], "text": text}, "report": report, "reply": "", "next": "route"}


def _answer_text(answer: Any) -> str:
    if isinstance(answer, dict):
        return str(answer.get("answer") or answer.get("text") or "")[:2_000]
    return str(answer)[:2_000]


# --- specialists ---------------------------------------------------------------------------------


async def delegate_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    pending = list(state.get("pending") or [])
    step = pending.pop(0)
    if state.get("lead") == "planner":
        await ctx.step("delegate", "planner", to=step)
    specialists = deps.specialists or SPECIALIST_NODES
    draft = await specialists[step](deps, parse(_text(state)))
    agents = dict(ctx.report.get("agents") or {})
    if draft.data:
        agents[draft.agent] = draft.data
    ctx.report["agents"] = agents
    return _leave(deps, drafts=[draft_to_state(draft)], pending=pending)


async def iac_specialist(deps: RunDeps, intent: Intent) -> Draft:
    """A3: the model designs declarations; compile + repair are the skill's (model-assisted)."""
    ctx = deps.ctx
    removed = await removal.plan(ctx)
    if removed is not None:
        return removed
    repository = (
        await ctx.inspect_repository(intent.repository_url) if intent.repository_url is not None else None
    )
    if not deps.thinker.available("iac") or (repository is not None and "error" in repository):
        return await iac.generate(ctx, intent)
    graph = await ctx.graph()
    kinds = (await ctx.call("list_kinds")).get("kinds", [])
    components = graph.get("components", [])
    existing = {item["handle"] for item in components}
    base_prompt = "\n\n".join(
        part
        for part in (
            fence_text(str(graph.get("octo") or ""), label="head.octo"),
            fence_facts(
                [
                    {
                        "handle": item.get("handle"),
                        "kind": item.get("kind"),
                        "parent": item.get("parentId"),
                    }
                    for item in components
                ],
                label="existing",
            ),
            fence_facts(
                [_catalog_fact(kind) for kind in kinds],
                label="catalog",
                max_bytes=MAX_CATALOG_BYTES,
            ),
            fence_facts(repository, label="github_repository") if repository is not None else "",
            f"Request:\n{deps.request.text}",
        )
        if part
    )
    draft = await deps.thinker.structured(
        OctoDraft, agent="iac", node="design", system=prompt("iac"), user=base_prompt
    )
    if draft is None:
        return await iac.generate(ctx, intent)
    decls, edges = _declarations(draft, existing)
    if not decls and not edges:
        if intent.builds:
            return await iac.generate(ctx, intent)
        return Draft("iac", base_revision=int(graph.get("revision", 0)), advice=["Nothing new to add."])

    async def revise(
        errors: list[JsonDict], current: list[Decl], links: list[Edge]
    ) -> tuple[list[Decl], list[Edge]] | None:
        fixed = await deps.thinker.structured(
            OctoDraft,
            agent="iac",
            node="repair",
            system=f"{prompt('iac')}\n\n{prompt('iac_repair')}",
            user="\n\n".join(
                (
                    base_prompt,
                    "Your declarations:\n" + "\n".join(decl.line() for decl in current),
                    "Your edges:\n" + "\n".join(edge.line() for edge in links),
                    fence_facts(errors[:20], label="diagnostics"),
                )
            ),
        )
        return _declarations(fixed, existing) if fixed is not None else None

    built = await iac.build(ctx, decls, edges, revise=revise, detail={"designer": "model"})
    if draft.rationale:
        built.data["rationale"] = draft.rationale[:500]
    return built


_CATALOG_FIELDS = ("allowedParents", "requiredAttrs", "attributes", "defaults", "companions", "connections")


def _catalog_fact(kind: JsonDict) -> JsonDict:
    """One kind of the design contract, without empty fields (the catalog is large)."""
    fact: JsonDict = {"typeKey": kind.get("typeKey")}
    fact.update({name: kind[name] for name in _CATALOG_FIELDS if kind.get(name)})
    return fact


def _declarations(draft: OctoDraft, existing: set[str]) -> tuple[list[Decl], list[Edge]]:
    decls = [
        Decl(
            item.alias.strip(),
            item.handle,
            dict(item.attrs),
            item.parent,
            owner=item.owner.strip() if item.owner else None,
            was=item.was.strip() if item.was else None,
        )
        for item in draft.declarations
        if item.handle not in existing
    ]
    handles = existing | {decl.handle for decl in decls}
    edges = [
        Edge(edge.source, edge.target, edge.intent.strip() or "triggers")
        for edge in draft.edges
        if edge.source in handles and edge.target in handles
    ]
    return decls, edges


async def _curated(deps: RunDeps, agent: str, candidate: Draft) -> Draft:
    """A4/A5/A8: the skill finds candidates, the model keeps what serves the request."""
    candidates = list(dict.fromkeys(candidate.op_notes.values()))
    if not candidates or not deps.thinker.available(agent):
        return candidate
    selection = await deps.thinker.structured(
        Selection,
        agent=agent,
        node="curate",
        system=prompt("curate").replace("{agent}", NAMES.get(agent, agent)),
        user="\n\n".join(
            (
                f"Request:\n{deps.request.text}",
                fence_facts(
                    [{"index": i, "change": note} for i, note in enumerate(candidates)], label="candidates"
                ),
                fence_facts({"data": candidate.data, "advice": candidate.advice}, label="analysis"),
            )
        ),
    )
    if selection is None:
        return candidate
    kept = {candidates[i] for i in selection.keep if 0 <= i < len(candidates)}
    ops: list[JsonDict] = []
    op_notes: dict[int, str] = {}
    for index, op in enumerate(candidate.ops):
        note = candidate.op_notes.get(index)
        if note is None or note in kept:
            if note is not None:
                op_notes[len(ops)] = note
            ops.append(op)
    dropped = [note for note in candidates if note not in kept]
    await deps.ctx.step("curate", agent, kept=len(kept), dropped=len(dropped))
    return Draft(
        candidate.agent,
        ops=ops,
        notes=[note for note in candidate.notes if note in kept or note not in candidates],
        op_notes=op_notes,
        advice=candidate.advice + [item[:300] for item in selection.advice],
        destructive=candidate.destructive,
        base_revision=candidate.base_revision,
        data=candidate.data,
    )


async def security_specialist(deps: RunDeps, intent: Intent) -> Draft:
    return await _curated(deps, "security", await security.analyze(deps.ctx))


async def cost_specialist(deps: RunDeps, intent: Intent) -> Draft:
    return await _curated(deps, "cost", await cost.analyze(deps.ctx))


async def advisor_specialist(deps: RunDeps, intent: Intent) -> Draft:
    production = intent.production or intent.reliability
    return await _curated(deps, "advisor", await advisor.analyze(deps.ctx, production=production))


async def classifier_specialist(deps: RunDeps, intent: Intent) -> Draft:
    """A7: exact Terraform-type matches are deterministic; the model classifies the rest."""
    ctx = deps.ctx
    generic = await classifier.generic_components(ctx)
    await ctx.step("plan", classifier.AGENT, generic=len(generic))
    if not generic:
        return Draft(
            classifier.AGENT, advice=["No generic components: every imported resource has a catalog kind."]
        )
    keys = await classifier.catalog_keys(ctx)
    decisions: dict[str, tuple[str | None, float, str]] = {
        item["handle"]: (
            str(item["terraformType"]),
            classifier.EXACT_CONFIDENCE,
            "its Terraform type is a catalog kind",
        )
        for item in generic
        if item.get("terraformType") in keys
    }
    unsure = [item for item in generic if item["handle"] not in decisions]
    if unsure and deps.thinker.available(classifier.AGENT):
        answer = await deps.thinker.structured(
            Classifications,
            agent=classifier.AGENT,
            node="classify",
            system=prompt("classifier"),
            user="\n\n".join(
                (
                    fence_facts(sorted(keys), label="catalog"),
                    fence_facts(
                        [
                            {
                                "handle": item["handle"],
                                "terraformType": item.get("terraformType"),
                                "attributes": sorted(item.get("overrides") or {})[:30],
                            }
                            for item in unsure[:50]
                        ],
                        label="candidates",
                    ),
                )
            ),
        )
        for row in answer.items if answer is not None else []:
            if row.handle in decisions or row.handle not in {item["handle"] for item in unsure}:
                continue
            type_key = row.typeKey if row.typeKey in keys else None
            decisions[row.handle] = (
                type_key,
                row.confidence if type_key else 0.0,
                row.reason[:200] or "model",
            )
    draft = classifier.build_draft(generic, decisions)
    await ctx.step("propose", classifier.AGENT, classified=len(draft.ops))
    return draft


SPECIALIST_NODES: dict[str, Callable[[RunDeps, Intent], Awaitable[Draft]]] = {
    "classifier": classifier_specialist,
    "iac": iac_specialist,
    "security": security_specialist,
    "cost": cost_specialist,
    "advisor": advisor_specialist,
}
assert set(SPECIALISTS) <= set(SPECIALIST_NODES)  # noqa: S101 - import-time wiring check


# --- gate / approve / finalize / summarize --------------------------------------------------------


def _drafts(state: RunState) -> list[Draft]:
    return [draft_from_state(item) for item in state.get("drafts") or []]


async def gate_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    ops = await reviewer.gate(ctx, _drafts(state))
    removing = reviewer.removals(ops)
    if removing and deps.interrupts:
        ctx.report["review"] = {**ctx.report.get("review", {}), "awaitingApproval": len(removing)}
        return _leave(deps, ops=ops, next="approve")
    return _leave(deps, ops=ops, next="finalize")


async def approve_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ops = list(state.get("ops") or [])
    removing = reviewer.removals(ops)
    answer = interrupt(
        {
            "kind": "approval",
            "prompt": f"The proposal removes {len(removing)} item(s) from the architecture. "
            "Prepare it for review anyway?",
            "options": ["approve", "decline"],
            "ops": len(ops),
        }
    )
    approved = (
        bool(answer.get("approve"))
        if isinstance(answer, dict) and "approve" in answer
        else (_answer_text(answer).strip().lower() in {"approve", "approved", "yes", "y", "ok"})
    )
    report = dict(state.get("report") or {})
    review = dict(report.get("review") or {})
    review.pop("awaitingApproval", None)
    if not approved:
        review["ok"] = False
        review["reasons"] = [*review.get("reasons", []), "Declined by the person before proposing"]
        ops = []
    report["review"] = review
    return {"ops": ops, "approved": approved, "report": report, "reply": ""}


async def finalize_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    lead = state.get("lead") or deps.request.agent
    proposal = await reviewer.submit(
        ctx,
        _drafts(state),
        list(state.get("ops") or []),
        title=proposal_title(lead, _text(state)),
        agent=lead,
    )
    if proposal is not None and deps.sandbox_verify:
        await verify_proposal(ctx, proposal, agent=lead)
    return _leave(deps, proposal_id=proposal)


async def verify_proposal(ctx: SkillContext, proposal_id: str, *, agent: str) -> None:
    """Render the proposal's graph and run ``tofu validate`` in the sandbox; the verdict goes on
    the report (``verify``) for the person and the summary. The proposal stays either way."""
    await ctx.step("verify", agent, proposalId=proposal_id)
    result = await ctx.call("sandbox_validate", proposalId=proposal_id)
    if "error" in result:
        ctx.report["verify"] = {"ok": None, "skipped": result["error"].get("message")}
        return
    ctx.report["verify"] = {
        "ok": bool(result.get("ok")),
        "steps": [
            {
                "id": step.get("id"),
                "ok": step.get("ok"),
                **({"skipped": True} if step.get("skipped") else {}),
            }
            for step in result.get("steps", [])
        ],
        "diagnostics": [
            f"{item.get('severity')}: {item.get('summary')}" for item in result.get("diagnostics", [])[:8]
        ],
    }
    if not result.get("ok"):
        review = ctx.report.setdefault("review", {"ok": True, "reasons": []})
        review.setdefault("reasons", []).append("The generated Terraform did not validate in the sandbox")


async def summarize_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    lead = state.get("lead") or deps.request.agent
    proposal = state.get("proposal_id")
    drafts = _drafts(state)
    # `agents` (the model's rationale) is deliberately absent: it can claim changes that the
    # reviewer dropped. The deterministic outcome block below is the only source of truth.
    facts = {
        "lead": lead,
        "proposalPrepared": bool(proposal),
        **{
            key: ctx.report.get(key)
            for key in ("plan", "notes", "advice", "review", "cost", "verify", "repository")
        },
    }
    reply = None
    if deps.thinker.available(lead):
        reply = await deps.thinker.complete(
            agent=lead,
            node="summarize",
            messages=[
                SystemMessage(content=f"{prompt('system')}\n\n{prompt('summarize')}"),
                HumanMessage(content=f"Request:\n{_text(state)}\n\n{fence_facts(facts)}"),
            ],
        )
    outcome = outcome_block(proposal, ctx.report)
    context = text_of(reply).strip() if reply is not None else ""
    if context:
        await ctx.say(f"{outcome}\n\n{context}")
    else:
        await ctx.say(summary_text(drafts, proposal, ctx.report))
    return _leave(deps)


# --- chat (A2) and reviewer-only (A6) -------------------------------------------------------------


async def chat_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    request = state["request"]
    intent = parse(_text(state))
    if not deps.thinker.available("chat"):
        await describe(ctx, intent)
        return _leave(deps)
    allowed = TOOLS_OF["chat"]
    schemas = tool_schemas(deps.tools.specs, allowed)
    messages: list[BaseMessage] = [
        SystemMessage(
            content=f"{prompt('system')}\n\n{prompt('chat')}\n\nArchitecture: `{request['architecture']}`."
        ),
        *history_messages(request.get("history") or []),
        HumanMessage(content=_text(state)),
    ]
    answered = False
    for step in range(deps.max_tool_steps + 1):
        last = step == deps.max_tool_steps
        reply = await deps.thinker.complete(
            agent="chat",
            node="chat",
            messages=messages,
            tools=None if last else schemas,
            on_token=lambda chunk: _speak(deps, chunk),
        )
        if reply is None:
            break
        answered = answered or bool(text_of(reply).strip())
        if not reply.tool_calls:
            break
        messages.append(reply)
        for call in reply.tool_calls:
            result = await _call_allowed(deps, call["name"], call.get("args") or {}, allowed)
            if call["name"] == "search_knowledge":
                for passage in result.get("passages", []) if isinstance(result, dict) else []:
                    source = {"title": passage.get("title"), "url": passage.get("url")}
                    if source not in ctx.sources:
                        ctx.sources.append(source)
            messages.append(ToolMessage(content=fence_tool(call["name"], result), tool_call_id=call["id"]))
    if not answered:
        await describe(ctx, intent)
    return _leave(deps)


async def _call_allowed(deps: RunDeps, name: str, args: JsonDict, allowed: tuple[str, ...]) -> JsonDict:
    if name not in allowed:
        return {"error": {"code": "OCTO_AGENT_403_TOOL_DENIED", "message": f"{name} is not available here"}}
    return await deps.tools.call(name, **args)


async def review_only_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    proposal = (state["request"].get("context") or {}).get("proposalId")
    if not proposal:
        await ctx.say(
            "The reviewer gates every proposal the other agents make. Pass a proposal to review its impact."
        )
        return _leave(deps)
    impact = await ctx.call("get_proposal_impact", proposalId=str(proposal))
    if "deltaCents" in impact:
        ctx.report["cost"] = {key: impact[key] for key in ("currentCents", "proposedCents", "deltaCents")}
    reply = None
    if deps.thinker.available("reviewer"):
        reply = await deps.thinker.complete(
            agent="reviewer",
            node="review",
            messages=[
                SystemMessage(content=f"{prompt('system')}\n\n{prompt('reviewer')}"),
                HumanMessage(content=fence_facts({"impact": impact})),
            ],
            on_token=lambda chunk: _speak(deps, chunk),
        )
    if reply is None or not text_of(reply).strip():
        await ctx.say(
            "Reviewed the proposal against the current head. "
            + (reviewer.describe_cost(ctx.report) or "No cost impact available.")
        )
    return _leave(deps)


__all__ = [
    "SPECIALIST_NODES",
    "RunDeps",
    "approve_node",
    "chat_node",
    "clarify_node",
    "delegate_node",
    "finalize_node",
    "gate_node",
    "review_only_node",
    "route_node",
    "summarize_node",
]
