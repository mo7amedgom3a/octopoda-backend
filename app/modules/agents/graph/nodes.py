"""The nodes of the agent graph. Each one thinks with a model and acts through the deterministic
skills, so a node always produces a result (the skills are the fallback when the model is not
configured, fails, returns invalid JSON or the run is out of budget).

Flow (``runtime.build_graph``)::

    route ─┬─ chat ──────────────────────────────────────────────► END   (A2, tool loop)
           ├─ tf_plan ───────────────────────────────────────────► END   (A10: a draft plan)
           ├─ review_only ───────────────────────────────────────► END   (A6 on a proposal)
           ├─ clarify ─► route                                          (interrupt: a question)
           ├─ analyze ─► requirements ─► delegate …                     (interrupt: choices)
           └─ delegate ⟲ (one specialist per step) ─► gate ─► sandbox ─┬─ delegate (repair)
                                                                         ├─ confirm ─┬─ delegate
                                                                         │           └─ approve / finalize
                                                                         ├─ approve ─► finalize
                                                                         └─ finalize ─┬─ summarize ─► END
                                                                                      └─ delegate (stale)

``sandbox`` tests every gated draft *before* anyone sees it: the graph the ops would produce is
rendered to the Terraform module tree and run through ``fmt -check``, ``init``, ``validate`` and a
credential-free ``plan -refresh=false`` in an isolated sandbox. A failure goes back to the IaC
designer with the diagnostics (≤ ``MAX_SANDBOX_REPAIRS``); the verdict and the plan counts go on the
report. ``finalize`` re-reads the head first: when the canvas, the DSL or another run moved it, the
warehouse rebases the proposal if nothing it touches changed, and otherwise the run redesigns once
on the new head instead of leaving a stale proposal.

Designing a workload (a GitHub repo, or the router's ``needs_requirements``) is a human-in-the-loop
ReAct loop: ``analyze`` reads the repo and states what it found, ``requirements`` asks the person
to pick their requirements (choices, never open questions), the specialists design to that sizing,
and ``confirm`` shows the design and asks to create it, redesign it cheaper / sturdier, or cancel.

Only ``finalize`` writes (``propose_changes``, once). Interrupts live in their own tiny nodes
because LangGraph re-runs an interrupted node from its start on resume.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.types import interrupt

from app.modules.agents.application import placement_questions as pq
from app.modules.agents.application import requirements as reqs
from app.modules.agents.application.catalog import AGENT_SPECS, NAMES, SPECIALISTS, proposal_title, route
from app.modules.agents.application.skills import (
    advisor,
    assess,
    classifier,
    cost,
    iac,
    placement,
    removal,
    reviewer,
    scan,
    security,
    tf_plan,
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
from app.modules.agents.graph.prompts import PROMPT_VERSION, prompt, with_skills
from app.modules.agents.graph.schemas import (
    Classifications,
    OctoDraft,
    Questionnaire,
    Route,
    Selection,
    TfPlanDraft,
)
from app.modules.agents.graph.state import RunState, draft_from_state, draft_to_state
from app.modules.agents.ports.outbound import AgentRequest, AgentTools, JsonDict, RunEmitter

TOOLS_OF = {spec.kind: spec.tools for spec in AGENT_SPECS}
MAX_GRAPH_LINES = 120
MAX_DESIGN_ROUNDS = 3  # the first design plus two "cheaper / more resilient" redesigns
MAX_SANDBOX_REPAIRS = 2  # redesigns after a failed sandbox test, per design round
MAX_SYNC_REDESIGNS = 1  # redesigns because the head moved under the run and the change overlaps
STALE_CODE = "OCTO_WH_409_STALE_REVISION"


@dataclass(slots=True)
class RunDeps:
    """Per-run collaborators (not state): the tools, the stream, the models and the skill context."""

    request: AgentRequest
    tools: AgentTools
    emit: RunEmitter
    thinker: Thinker
    interrupts: bool  # a checkpointer is attached, so the graph may stop and resume
    max_tool_steps: int = 6
    sandbox_verify: bool = False  # test every draft in the sandbox (fmt/init/validate/plan) first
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
    if ctx._repository is None and state.get("repository"):
        ctx._repository = dict(state["repository"] or {})  # read once per run (GitHub rate limit)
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


async def route_node(  # noqa: PLR0911 - one exit per route
    state: RunState, deps: RunDeps
) -> dict[str, Any]:
    ctx = _enter(deps, state)
    request = state["request"]
    agent, text = request["agent"], _text(state)
    ctx.report.setdefault("promptVersion", PROMPT_VERSION)
    if agent == "reviewer":
        return _leave(deps, lead="reviewer", next="review_only")
    if agent == assess.AGENT:
        return _leave(deps, lead=assess.AGENT, next="assess")
    if agent == tf_plan.AGENT:
        return _leave(deps, lead=tf_plan.AGENT, next="tf_plan")
    if agent not in {"chat", "planner"}:
        steps = [agent]
        await ctx.step("plan", agent, steps=steps)
        ctx.report["plan"] = steps
        kinds = pq.detect(text) if agent == "iac" and await removal.detect(ctx) is None else []
        return _leave(
            deps,
            lead=agent,
            steps=steps,
            pending=steps,
            placement_kinds=kinds,
            next="placement" if kinds else "delegate",
        )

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
    removing = False
    if change and agent in {"chat", "planner"} and (target := await removal.detect(ctx)) is not None:
        steps, question, removing = ["iac"], None, True
        ctx.report["routing"] = f"Explicit removal of `{target['handle']}`."
    ask = False
    if (
        change
        and not removing
        and agent in {"chat", "planner"}
        and (
            intent.repository_url is not None
            or onboarding(state)
            or (decision is not None and decision.needs_requirements)
        )
    ):
        steps = steps if "iac" in steps else ["iac", *steps]
        ask = await _requirements_known_or_ask(ctx, state, deps)
        question = None if ask else question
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
    kinds = (
        pq.detect(text, decision.adds if decision is not None else None)
        if not removing and "iac" in steps
        else []
    )
    return _leave(
        deps,
        lead="planner",
        steps=steps,
        pending=steps,
        placement_kinds=kinds,
        next="analyze" if ask else ("placement" if kinds else "delegate"),
    )


async def _requirements_known_or_ask(ctx: SkillContext, state: RunState, deps: RunDeps) -> bool:
    """Use the session's earlier answers, ask (durable runs) or assume the recommended ones."""
    known = _known_requirements(state)
    if known is not None:
        ctx.report["requirements"] = known
        return False
    if deps.interrupts:
        return True
    await reqs.assume(ctx)
    return False


def _known_requirements(state: RunState) -> dict[str, Any] | None:
    if state.get("requirements"):
        return dict(state["requirements"] or {})
    return reqs.restore((state["request"].get("context") or {}).get("requirements"))


# --- analyze / requirements (human in the loop) ---------------------------------------------------


async def analyze_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    """Read the repo (if any), say what the app needs, and prepare the requirement choices."""
    ctx = _enter(deps, state)
    url = parse(_text(state)).repository_url
    bound = onboarding(state)
    await ctx.step("analyze", "planner", repository=url or ("bound" if bound else None))
    repository = await ctx.inspect_repository(url) if url is not None or bound else None
    lines: list[str] = []
    if repository is not None and "error" in repository:
        lines.append(
            f"I could not read the repository ({repository['error'].get('message', 'unknown error')}), "
            "so I will design from your message."
        )
        repository = None
    findings = _findings(repository) if repository is not None else ""
    base = reqs.questionnaire(repository)
    tailored: list[dict[str, Any]] | None = None
    if deps.thinker.available("planner"):
        result = await deps.thinker.structured(
            Questionnaire,
            agent="planner",
            node="requirements",
            system=prompt("requirements"),
            user="\n\n".join(
                part
                for part in (
                    fence_facts(repository, label="github_repository") if repository is not None else "",
                    fence_facts([item.as_json() for item in base], label="question_bank"),
                    f"Request:\n{_text(state)}",
                )
                if part
            ),
        )
        if result is not None:
            findings = result.findings.strip()[:1200] or findings
            tailored = [item.model_dump() for item in result.questions]
    if findings:
        lines.insert(0, f"**What I found.** {findings}")
    lines.append(
        "Before I design it, pick the answers that fit. I size the architecture from them and "
        "show you the design before anything is proposed."
    )
    await ctx.say("\n\n".join(lines) + "\n\n")
    payload = reqs.interrupt_payload(reqs.tailor(base, tailored), "A few choices to size the design")
    return _leave(
        deps,
        questionnaire=payload,
        repository=ctx._repository if ctx._repository and "error" not in ctx._repository else None,
        next="requirements",
    )


def onboarding(state: RunState) -> bool:
    """A repository-onboarding run: the design comes from the repository bound to the architecture."""
    return isinstance((state["request"].get("context") or {}).get("onboarding"), dict)


def _findings(repository: dict[str, Any]) -> str:
    profile = repository.get("profile") or {}
    overview = str(profile.get("overview") or "").strip()
    parts = [overview or str(repository.get("description") or "").strip()]
    if not overview and profile.get("technologies"):
        parts.append("Stack: " + ", ".join(map(str, profile["technologies"])) + ".")
    if not overview and profile.get("assetDirectories"):
        parts.append("Static assets: " + ", ".join(map(str, profile["assetDirectories"])) + ".")
    files = [str(item.get("path")) for item in repository.get("files", [])][:6]
    if files:
        parts.append("Read: " + ", ".join(f"`{item}`" for item in files) + ".")
    return " ".join(part for part in parts if part)


async def requirements_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    """Interrupt with the choices; the answers size the design (``requirements.sizing``)."""
    payload = dict(state.get("questionnaire") or reqs.interrupt_payload(reqs.questionnaire(), "Requirements"))
    answer = interrupt(payload)
    answers, note = _choices(answer, payload)
    summary = {
        **reqs.summary(answers, list(payload.get("questions") or [])),
        **({"note": note} if note else {}),
    }
    ctx = _enter(deps, {**state, "reply": ""})
    ctx.report["requirements"] = summary
    sizing = summary["sizing"]
    await ctx.say(f"Designing a **{sizing['tier']}** setup for: " + "; ".join(summary["labels"]) + ".\n\n")
    text = (
        _text(state)
        + "\n\nRequirements (chosen by the person):\n"
        + "\n".join(f"- {line}" for line in summary["labels"])
    )
    if note:
        text += f"\n- Note: {note}"
    return _leave(
        deps,
        request={**state["request"], "text": text},
        requirements=summary,
        questionnaire=None,
        next="placement" if state.get("placement_kinds") else "delegate",
    )


def _choices(answer: Any, payload: dict[str, Any]) -> tuple[dict[str, list[str]], str]:
    """The validated answers (the API validated them already); recommended ones if unusable."""
    questions = [
        reqs.Question(
            str(item.get("id")),
            str(item.get("prompt")),
            tuple(
                reqs.Option(str(opt.get("id")), str(opt.get("label"))) for opt in item.get("options") or []
            ),
            bool(item.get("multi")),
            item.get("recommended"),
        )
        for item in payload.get("questions") or []
    ]
    note = ""
    if isinstance(answer, dict):
        note = str(answer.get("note") or "").strip()[:500]
        given = answer.get("answers")
        if isinstance(given, dict):
            try:
                return reqs.validate_answers(payload, given), note
            except reqs.AnswerError:
                pass
        note = note or _answer_text(answer).strip()[:500]
    return reqs.recommended_answers(questions), note


async def placement_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    """Ask where each networked resource goes, from the catalog, one stage at a time.

    Stage one asks what depends on nothing (``tier``: private, recommended, or public); the answers
    unlock the follow-ups (``access`` for a private instance, ``inbound`` for a public one, who may
    reach a private database). The node loops on itself until nothing is left, then designs with
    the answers (``report.placementChoices``). A run that cannot pause takes the recommendations
    and says so. Interrupts re-run this node from its start, so nothing is said before asking."""
    kinds = list(state.get("placement_kinds") or [])
    answers = {kind: dict(given) for kind, given in (state.get("placement_answers") or {}).items()}
    profiles: dict[str, dict[str, Any]] = {}
    for kind in kinds:
        found = await deps.tools.call("get_kind", typeKey=kind)
        if "error" not in found and (found.get("network") or {}).get("questions"):
            profiles[kind] = found
    items = pq.pending(profiles, answers)
    if items and deps.interrupts:
        answer = interrupt(pq.payload(items, answers))
        answers = pq.merge(answer, items, answers)
        return {"placement_answers": answers, "next": "placement"}
    assumed = bool(items)
    if assumed:
        answers = pq.assume(profiles)
    ctx = _enter(deps, state)
    chosen = pq.summary(profiles, answers)
    ctx.report["placementChoices"] = answers
    ctx.report["placementAnswers"] = chosen
    if chosen:
        lead = "I assumed the recommended placement" if assumed else "Placement"
        await ctx.say(
            f"**{lead}:** "
            + "; ".join(f"{row['display']} — {row['label'].removesuffix(' (recommended)')}" for row in chosen)
            + ".\n\n"
        )
        await ctx.step("placement", state.get("lead") or deps.request.agent, choices=answers)
    return _leave(deps, placement_answers=answers, next="delegate")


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
    return _leave(deps, drafts=[{**draft_to_state(draft), "round": state.get("round", 0)}], pending=pending)


#: A3's system prompt: ``iac.md`` plus what the exporter already does with each declaration
#: (``skills/platform/octo-to-terraform``), so the designer does not hand-write what is injected.
_IAC_SYSTEM = with_skills(
    "iac", ("octo-to-terraform", "What the exporter already does (do not repeat it in the spec)")
)


async def iac_specialist(deps: RunDeps, intent: Intent) -> Draft:
    """A3: the model designs declarations; compile + repair are the skill's (model-assisted)."""
    ctx = deps.ctx
    removed = await removal.plan(ctx)
    if removed is not None:
        return removed
    bound = isinstance((ctx.request.context or {}).get("onboarding"), dict)
    repository = (
        await ctx.inspect_repository(intent.repository_url)
        if intent.repository_url is not None or bound
        else None
    )
    if not deps.thinker.available("iac") or (repository is not None and "error" in repository):
        return await iac.generate(ctx, intent)
    graph = await ctx.graph()
    kinds = (await ctx.call("list_kinds")).get("kinds", [])
    components = graph.get("components", [])
    existing = {item["handle"] for item in components}
    network = placement.Topology.from_graph(graph).fact()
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
            fence_facts(_requirements_fact(ctx), label="requirements")
            if ctx.report.get("requirements")
            else "",
            fence_facts(network, label="network") if network else "",
            fence_facts(graph.get("openProposals"), label="open_proposals")
            if graph.get("openProposals")
            else "",
            fence_facts(ctx.report.get("placementAnswers"), label="placement_choices")
            if ctx.report.get("placementAnswers")
            else "",
            _sandbox_feedback(ctx),
            f"Request:\n{deps.request.text}",
        )
        if part
    )
    draft = await deps.thinker.structured(
        OctoDraft, agent="iac", node="design", system=_IAC_SYSTEM, user=base_prompt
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
            system=f"{_IAC_SYSTEM}\n\n{prompt('iac_repair')}",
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


def _sandbox_feedback(ctx: SkillContext) -> str:
    """The last sandbox failure, for the redesign that must fix it."""
    feedback = ctx.report.get("sandboxFeedback")
    if not feedback:
        return ""
    return (
        "Your previous design rendered to Terraform that failed the sandbox test "
        "(fmt/init/validate/plan). Fix the declarations so the generated code passes:\n"
        + fence_facts(feedback, label="sandbox_diagnostics")
    )


def _requirements_fact(ctx: SkillContext) -> JsonDict:
    known = ctx.report.get("requirements") or {}
    return {key: known.get(key) for key in ("labels", "note", "sizing", "assumed") if known.get(key)}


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
    """The drafts of the current design round (a redesign at review starts a new round)."""
    current = state.get("round", 0)
    return [
        draft_from_state({key: value for key, value in item.items() if key != "round"})
        for item in state.get("drafts") or []
        if item.get("round", 0) == current
    ]


async def gate_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    ops = await reviewer.gate(ctx, _drafts(state))
    removing = reviewer.removals(ops)
    known = state.get("requirements") or ctx.report.get("requirements") or {}
    if ops and known and not known.get("assumed") and deps.interrupts and not state.get("confirmed"):
        await ctx.say(design_summary(ops, ctx.report))
        return _leave(deps, ops=ops, next="sandbox", after_sandbox="confirm")
    if removing and deps.interrupts:
        ctx.report["review"] = {**ctx.report.get("review", {}), "awaitingApproval": len(removing)}
        return _leave(deps, ops=ops, next="sandbox", after_sandbox="approve")
    return _leave(deps, ops=ops, next="sandbox", after_sandbox="finalize")


async def sandbox_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    """Test the gated draft's Terraform in a sandbox before anyone reviews or proposes it.

    ``fmt -check`` → ``init`` → ``validate`` → ``plan -refresh=false`` (mock credentials, offline
    providers) on the module tree the ops would produce. A failure is fed back to the IaC designer
    (a new round with the diagnostics) up to ``MAX_SANDBOX_REPAIRS`` times; after that the draft
    goes on with the failure on the review. Checkpointed like every node: a resumed run does not
    test the same draft twice.
    """
    ctx = _enter(deps, state)
    after = str(state.get("after_sandbox") or "finalize")
    ops = list(state.get("ops") or [])
    if not deps.sandbox_verify or not ops:
        return _leave(deps, next=after)
    lead = state.get("lead") or deps.request.agent
    attempt = int(state.get("sandbox_attempt") or 0) + 1
    await ctx.step("sandbox", lead, attempt=attempt, ops=len(ops))
    result = await ctx.call("sandbox_validate", ops=ops, plan=True)
    verdict = sandbox_verdict(result, attempt=attempt)
    ctx.report["verify"] = verdict
    await ctx.say(sandbox_text(verdict))
    if verdict.get("ok") is not False:
        ctx.report.pop("sandboxFeedback", None)
        return _leave(deps, next=after, sandbox_attempt=0)
    steps = list(state.get("steps") or [])
    repairable = "iac" in steps and deps.thinker.available("iac")
    if repairable and attempt <= MAX_SANDBOX_REPAIRS:
        ctx.report["sandboxFeedback"] = _feedback(result)
        ctx.forget_graph()
        return _leave(
            deps,
            next="delegate",
            round=int(state.get("round", 0)) + 1,
            pending=steps,
            ops=[],
            sandbox_attempt=attempt,
        )
    review = ctx.report.setdefault("review", {"ok": True, "reasons": []})
    review.setdefault("reasons", []).append("The generated Terraform did not pass the sandbox test")
    ctx.report.pop("sandboxFeedback", None)
    return _leave(deps, next=after, sandbox_attempt=0)


def sandbox_verdict(result: JsonDict, *, attempt: int = 1) -> JsonDict:
    """The report's ``verify``: ``ok`` is ``None`` when the sandbox could not run at all."""
    if "error" in result:
        return {"ok": None, "skipped": str(result["error"].get("message", "sandbox unavailable"))[:200]}
    verdict: JsonDict = {
        "ok": bool(result.get("ok")),
        "attempt": attempt,
        "steps": [
            {
                "id": step.get("id"),
                "ok": step.get("ok"),
                **({"skipped": True} if step.get("skipped") else {}),
            }
            for step in result.get("steps", [])
        ],
        "diagnostics": [
            f"{item.get('severity')}: {item.get('summary')}"
            + (f" ({item['file']}:{item['line']})" if item.get("file") and item.get("line") else "")
            for item in result.get("diagnostics", [])[:8]
        ],
    }
    plan = result.get("plan")
    if isinstance(plan, dict):
        verdict["plan"] = {
            key: plan[key]
            for key in ("ok", "add", "change", "destroy", "replace", "missing", "skipped")
            if key in plan
        }
    return verdict


def sandbox_text(verdict: JsonDict) -> str:
    """One line for the chat: which checks ran and passed, and what the plan would create."""
    if verdict.get("ok") is None:
        return f"_Sandbox test skipped: {verdict.get('skipped')}._\n\n"
    marks = " · ".join(
        f"{step['id']} {'-' if step.get('skipped') else '✓' if step.get('ok') else '✗'}"
        for step in verdict.get("steps", [])
    )
    plan = verdict.get("plan") or {}
    counts = (
        f" — plan: +{plan.get('add', 0)} to add, ~{plan.get('change', 0)} to change, "
        f"-{plan.get('destroy', 0)} to destroy"
        if plan.get("ok") and "add" in plan
        else ""
    )
    if verdict.get("ok"):
        return f"**Tested in the sandbox** ({marks}){counts}.\n\n"
    problems = "\n".join(f"- {line}" for line in verdict.get("diagnostics", [])[:4])
    return f"**Sandbox test failed** ({marks}).\n{problems}\n\n"


def _feedback(result: JsonDict) -> list[JsonDict]:
    diagnostics = [
        {key: item.get(key) for key in ("severity", "summary", "detail", "file", "line") if item.get(key)}
        for item in result.get("diagnostics", [])[:12]
    ]
    plan = result.get("plan") or {}
    if plan.get("missing"):
        diagnostics.append({"severity": "warning", "summary": "not planned", "detail": plan["missing"][:10]})
    return diagnostics or [{"severity": "error", "summary": "the sandbox test failed without diagnostics"}]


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


def design_summary(ops: list[JsonDict], report: JsonDict) -> str:
    """What the person reviews before the proposal: the components, the sizing, the budget."""
    known = report.get("requirements") or {}
    sizing = known.get("sizing") or {}
    kinds: dict[str, int] = {}
    for op in ops:
        if op.get("op") == "component.add":
            kind = str(op.get("component", {}).get("kind", "component"))
            kinds[kind] = kinds.get(kind, 0) + 1
    lines = [
        f"**Design ({sizing.get('tier', 'custom')}).** "
        + ", ".join(
            f"{count} x {_kind_label(kind)}" if count > 1 else _kind_label(kind)
            for kind, count in kinds.items()
        )
        + "."
    ]
    if sizing:
        lines.extend(_sizing_lines(sizing, kinds))
    added = {str(op.get("component", {}).get("handle")) for op in ops if op.get("op") == "component.add"}
    for item in report.get("placement") or []:
        if item.get("handle") in added:
            lines.append(f"- Placement: {placement.describe(item)} ({item.get('why')}).")
    budget = reqs.budget_label(known.get("answers") or {})
    if budget:
        lines.append(f"- Budget: {budget}. The proposal shows the real monthly estimate against it.")
    review = report.get("review") or {}
    if review.get("dropped"):
        lines.append(f"- The reviewer dropped {len(review['dropped'])} change(s) that did not validate.")
    return "\n".join(lines) + "\n\n"


def _sizing_lines(sizing: JsonDict, kinds: dict[str, int]) -> list[str]:
    """How the tier shows in the design; only for the kinds the design actually has."""
    lines: list[str] = []
    if "aws_rds_cluster" in kinds:
        low, high = sizing.get("aurora_min_acu"), sizing.get("aurora_max_acu")
        pause = sizing.get("auto_pause_seconds")
        extras = [f"pauses after {int(pause) // 60} min idle"] if pause else []
        if sizing.get("reader"):
            extras.append("a reader in a second AZ")
        lines.append(
            f"- Database: Aurora MySQL Serverless v2, {low} to {high} ACU"
            + (f", {', '.join(extras)}" if extras else "")
            + f"; backups {sizing.get('backup_days')} days."
        )
    if "aws_lambda_function" in kinds:
        lines.append(f"- Functions: {sizing.get('lambda_memory')} MB Lambda.")
    lines.extend(f"- {note}" for note in sizing.get("notes") or [])
    return lines


def _kind_label(kind: str) -> str:
    return kind.removeprefix("aws_").replace("_", " ")


async def confirm_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    """Interrupt: create the proposal, redesign one tier cheaper / sturdier, or cancel."""
    known = dict(state.get("requirements") or (state.get("report") or {}).get("requirements") or {})
    tier = str((known.get("sizing") or {}).get("tier") or "standard")
    answer = interrupt(reqs.review_payload(tier, "Review the design before I create the proposal"))
    choice = _decision(answer)
    report = dict(state.get("report") or {})
    current = int(state.get("round", 0))
    if choice in {"cheaper", "resilient"} and current + 1 < MAX_DESIGN_ROUNDS:
        shift = int(known.get("shift", 0)) + (-1 if choice == "cheaper" else 1)
        updated = {
            **known,
            **reqs.summary(known.get("answers") or {}, known.get("questions") or [], shift=shift),
        }
        report["requirements"] = updated
        return {
            "requirements": updated,
            "report": report,
            "round": current + 1,
            "pending": list(state.get("steps") or ["iac"]),
            "ops": [],
            "reply": "",
            "next": "delegate",
            "sandbox_attempt": 0,
        }
    if choice == "cancel":
        review = dict(report.get("review") or {})
        review["ok"] = False
        review["reasons"] = [*review.get("reasons", []), "Cancelled by the person at review"]
        report["review"] = review
        return {"ops": [], "report": report, "reply": "", "confirmed": False, "next": "finalize"}
    removing = reviewer.removals(list(state.get("ops") or []))
    return {
        "confirmed": True,
        "report": report,
        "reply": "",
        "next": "approve" if removing else "finalize",
    }


def _decision(answer: Any) -> str:
    """The review choice: ``answers.decision`` (choices), else read from a free-text answer."""
    text = str(answer)
    if isinstance(answer, dict):
        given = (answer.get("answers") or {}).get(reqs.REVIEW_QUESTION)
        if isinstance(given, list) and given:
            given = given[0]
        if isinstance(given, str) and given:
            return given
        text = "cancel" if answer.get("approve") is False else _answer_text(answer)
    text = text.strip().lower()
    keywords = (("cheap", "cheaper"), ("resilien", "resilient"), ("sturd", "resilient"))
    chosen = next((value for word, value in keywords if word in text), None)
    if chosen is None and text in {"cancel", "no", "stop", "decline"}:
        chosen = "cancel"
    return chosen or "create"


async def finalize_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    ctx = _enter(deps, state)
    lead = state.get("lead") or deps.request.agent
    drafts = _drafts(state)
    ops = list(state.get("ops") or [])
    if ops:
        await sync_with_head(ctx, drafts, agent=lead)
    proposal = await reviewer.submit(ctx, drafts, ops, title=proposal_title(lead, _text(state)), agent=lead)
    stale = proposal is None and (ctx.report.get("sync") or {}).get("state") == "conflict"
    redesigns = int(state.get("sync_redesigns") or 0)
    if stale and redesigns < MAX_SYNC_REDESIGNS and state.get("steps"):
        # The head moved under this run and the change overlaps what moved: design again on the
        # new head rather than leave a proposal a person could never accept.
        review = ctx.report.get("review") or {}
        review["reasons"] = [reason for reason in review.get("reasons", []) if "stale" not in reason.lower()]
        review["ok"] = True
        await ctx.say(
            "_The architecture changed while I was working, and my change overlaps it. "
            "Redesigning on the latest version…_\n\n"
        )
        ctx.forget_graph()
        return _leave(
            deps,
            next="delegate",
            round=int(state.get("round", 0)) + 1,
            pending=list(state.get("steps") or []),
            ops=[],
            sync_redesigns=redesigns + 1,
            sandbox_attempt=0,
        )
    if proposal is not None and deps.sandbox_verify and not ctx.report.get("verify"):
        await verify_proposal(ctx, proposal, agent=lead)
    if proposal is not None:
        reqs.record_budget_fit(ctx.report)
    return _leave(deps, proposal_id=proposal, next="summarize")


async def sync_with_head(ctx: SkillContext, drafts: list[Draft], *, agent: str) -> None:
    """Re-read the head right before proposing. A move (a canvas edit, a DSL save, another run's
    proposal accepted, or the person taking minutes at review) is recorded on the report; the
    warehouse then rebases the proposal when nothing it touches changed."""
    base = next((draft.base_revision for draft in drafts if draft.base_revision is not None), None)
    ctx.forget_graph()
    head = int((await ctx.graph()).get("revision", 0))
    if base is None or base == head:
        return
    ctx.report["sync"] = {"state": "moved", "fromRevision": base, "toRevision": head}
    await ctx.step("sync", agent, fromRevision=base, toRevision=head)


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
            for key in (
                "plan",
                "notes",
                "advice",
                "review",
                "cost",
                "verify",
                "repository",
                "budgetFit",
                "placement",
            )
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


# --- the Terraform planner (A10) ------------------------------------------------------------------

#: The planner's one structured call carries the parts of the skills it needs (it cannot call
#: ``activate_skill`` mid-answer): the spec's rules, the style guide's variables/outputs, and tests.
_TF_PLAN_SYSTEM = with_skills(
    "tf_plan",
    ("octo-to-terraform", "What the exporter already does (do not repeat it in the spec)"),
    ("octo-to-terraform", "The spec"),
    ("octo-to-terraform", "Before you return the spec"),
    ("terraform-style-guide", "Variables"),
    ("terraform-style-guide", "Outputs"),
    ("terraform-test", "Test File Structure"),
)
MAX_SPEC_SCHEMA_BYTES = 24_000


async def tf_plan_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    """A10: write → check (repair ≤ 2) → sandbox test (repair ≤ 2) → save a draft plan."""
    ctx = _enter(deps, state)
    design: tf_plan.Design | None = None
    if deps.thinker.available(tf_plan.AGENT):

        async def design(
            context: JsonDict, feedback: JsonDict | None, previous: JsonDict | None
        ) -> tuple[JsonDict, str] | None:
            facts = {key: value for key, value in context.items() if key != "specSchema"}
            parts = [
                fence_facts(facts, label="plan_context", max_bytes=MAX_CATALOG_BYTES),
                fence_facts(context.get("specSchema"), label="spec_schema", max_bytes=MAX_SPEC_SCHEMA_BYTES),
            ]
            if previous is not None:
                parts.append(fence_facts(previous, label="your_previous_spec", max_bytes=MAX_CATALOG_BYTES))
            if feedback and feedback.get("issues"):
                parts.append(fence_facts(feedback["issues"], label="issues"))
            if feedback and feedback.get("sandbox"):
                parts.append(fence_facts(feedback["sandbox"], label="sandbox_diagnostics"))
            parts.append(f"Request:\n{deps.request.text or '(none: plan a sensible default)'}")
            draft = await deps.thinker.structured(
                TfPlanDraft,
                agent=tf_plan.AGENT,
                node="tf_plan" if feedback is None else "tf_repair",
                system=_TF_PLAN_SYSTEM,
                user="\n\n".join(parts),
            )
            return (draft.spec, draft.summary) if draft is not None else None

    await tf_plan.plan(ctx, design=design, sandbox=deps.sandbox_verify)
    return _leave(deps, next="end")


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
    # Security: scan the proposal and the head in the sandbox; report what the proposal introduces.
    security_review = await scan.introduced_by(ctx, str(proposal), "reviewer")
    ctx.report["securityReview"] = security_review
    if security_review.get("blocking"):
        review = ctx.report.setdefault("review", {"ok": True, "reasons": []})
        review["ok"] = False
        review.setdefault("reasons", []).append(
            f"The proposal introduces {security_review['blocking']} critical/high finding(s)"
        )
    reply = None
    if deps.thinker.available("reviewer"):
        reply = await deps.thinker.complete(
            agent="reviewer",
            node="review",
            messages=[
                SystemMessage(content=f"{prompt('system')}\n\n{prompt('reviewer')}"),
                HumanMessage(content=fence_facts({"impact": impact, "security": security_review})),
            ],
            on_token=lambda chunk: _speak(deps, chunk),
        )
    if reply is None or not text_of(reply).strip():
        await ctx.say(
            "Reviewed the proposal against the current head. "
            + (reviewer.describe_cost(ctx.report) or "No cost impact available.")
            + "\n\n"
            + security_text(security_review)
        )
    return _leave(deps)


async def assess_node(state: RunState, deps: RunDeps) -> dict[str, Any]:
    """Assess ``context.proposalId`` (report only): the onboarding report reads ``assessment``."""
    ctx = _enter(deps, state)
    proposal = (state["request"].get("context") or {}).get("proposalId")
    if not proposal:
        await ctx.say("Pass a proposal to assess.")
        return _leave(deps)
    report = await assess.assess(ctx, str(proposal))
    await ctx.say(assess.describe(report) + "\n")
    return _leave(deps)


def security_text(review: JsonDict) -> str:
    """What a proposal does to the architecture's security (sandbox scans of head and proposal)."""
    if review.get("skipped"):
        return f"Security scan skipped: {review['skipped']}."
    lines = ["**Security (sandbox scan of the proposal vs the current head)**"]
    introduced, resolved = review.get("introduced") or [], review.get("resolved") or []
    lines += [f"- New: {item}" for item in introduced] or ["- Introduces no new findings."]
    lines += [f"- Resolves: {item}" for item in resolved]
    return "\n".join(lines)


__all__ = [
    "SPECIALIST_NODES",
    "RunDeps",
    "approve_node",
    "assess_node",
    "chat_node",
    "clarify_node",
    "delegate_node",
    "finalize_node",
    "gate_node",
    "review_only_node",
    "route_node",
    "summarize_node",
]
