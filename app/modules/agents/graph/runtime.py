"""``LangGraphRuntime``: the production ``AgentRuntime`` (``AGENTS_RUNTIME=langgraph``).

One ``StateGraph`` serves every agent (see ``nodes``). Models come from a provider router with
per-agent tiers; usage is metered against the run's token budget and returned as
``llm_calls``. With a checkpointer (durable runs) the graph is checkpointed after every node under
``thread_id = run id``: a retried activity continues where the crashed one stopped, and the
``clarify`` / ``requirements`` / ``placement`` / ``confirm`` / ``approve`` nodes may interrupt the
run to ask the person.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.modules.agents.application.budget import RunMeter
from app.modules.agents.application.catalog import AGENT_SPECS
from app.modules.agents.graph import nodes
from app.modules.agents.graph.models import ModelRouter, Thinker
from app.modules.agents.graph.nodes import RunDeps
from app.modules.agents.graph.state import RunState
from app.modules.agents.ports.outbound import (
    AgentOutcome,
    AgentRequest,
    AgentSpec,
    AgentTools,
    RunEmitter,
)

RECURSION_LIMIT = 60


class LangGraphRuntime:
    name = "langgraph"

    def __init__(
        self,
        router: ModelRouter,
        *,
        token_budget: int = 60_000,
        prices: dict[str, tuple[int, int]] | None = None,
        max_tool_steps: int = 6,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        sandbox_verify: bool = False,
    ) -> None:
        self._sandbox_verify = sandbox_verify
        self.router = router
        self.model = router.name_for("planner") if router.configured else "langgraph/unconfigured"
        self._budget = token_budget
        self._prices = prices or {}
        self._max_tool_steps = max_tool_steps
        self.checkpointer = checkpointer

    @property
    def configured(self) -> bool:
        return self.router.configured

    def agents(self) -> tuple[AgentSpec, ...]:
        return AGENT_SPECS

    async def run(self, request: AgentRequest, tools: AgentTools, emit: RunEmitter) -> AgentOutcome:
        meter = RunMeter(budget=self._budget, prices=dict(self._prices))
        deps = RunDeps(
            request=request,
            tools=tools,
            emit=emit,
            thinker=Thinker(self.router, meter, emit),
            interrupts=self.checkpointer is not None,
            max_tool_steps=self._max_tool_steps,
            sandbox_verify=self._sandbox_verify,
        )
        graph = build_graph(deps, checkpointer=self.checkpointer)
        config: Any = {
            "configurable": {"thread_id": request.run_id or str(uuid4())},
            "recursion_limit": RECURSION_LIMIT,
        }
        result = await graph.ainvoke(await self._input(graph, config, request), config)
        pending = result.get("__interrupt__") or []
        report = dict(result.get("report") or {})
        report.pop("clarified", None)
        if meter.exhausted:
            report["budget"] = {"exhausted": True, "used": meter.used, "limit": self._budget}
        return AgentOutcome(
            reply=str(result.get("reply") or "").strip(),
            proposal_id=result.get("proposal_id"),
            sources=list(result.get("sources") or []),
            report=report,
            input_tokens=meter.input_tokens,
            output_tokens=meter.output_tokens,
            cost_micros=meter.cost_micros,
            llm_calls=list(meter.calls),
            interrupt=dict(pending[0].value) if pending else None,
        )

    async def _input(self, graph: Any, config: Any, request: AgentRequest) -> Any:
        if self.checkpointer is not None and request.run_id:
            if request.resume is not None:
                return Command(resume=request.resume)
            saved = await graph.aget_state(config)
            if saved.values and saved.next and not saved.interrupts:
                return None  # a retried run: continue after the last checkpoint
        return initial_state(request)


def initial_state(request: AgentRequest) -> RunState:
    return {
        "request": {
            "agent": request.agent,
            "text": request.text,
            "architecture": request.architecture,
            "context": dict(request.context),
            "history": [dict(turn) for turn in request.history],
        },
        "drafts": [],
        "report": {},
        "sources": [],
        "reply": "",
        "round": 0,
    }


def build_graph(deps: RunDeps, *, checkpointer: BaseCheckpointSaver[Any] | None = None) -> Any:
    builder: StateGraph[RunState] = StateGraph(RunState)

    def bind(fn: Any) -> Any:
        async def node(state: RunState) -> dict[str, Any]:
            update: dict[str, Any] = await fn(state, deps)
            return update

        node.__name__ = fn.__name__
        return node

    for name, fn in (
        ("route", nodes.route_node),
        ("clarify", nodes.clarify_node),
        ("analyze", nodes.analyze_node),
        ("requirements", nodes.requirements_node),
        ("placement", nodes.placement_node),
        ("confirm", nodes.confirm_node),
        ("chat", nodes.chat_node),
        ("review_only", nodes.review_only_node),
        ("assess", nodes.assess_node),
        ("tf_plan", nodes.tf_plan_node),
        ("delegate", nodes.delegate_node),
        ("gate", nodes.gate_node),
        ("sandbox", nodes.sandbox_node),
        ("approve", nodes.approve_node),
        ("finalize", nodes.finalize_node),
        ("summarize", nodes.summarize_node),
    ):
        builder.add_node(name, bind(fn))
    builder.add_edge(START, "route")
    builder.add_conditional_edges(
        "route",
        _next,
        {
            "clarify": "clarify",
            "analyze": "analyze",
            "chat": "chat",
            "review_only": "review_only",
            "assess": "assess",
            "tf_plan": "tf_plan",
            "placement": "placement",
            "delegate": "delegate",
            "end": END,
        },
    )
    builder.add_edge("clarify", "route")
    builder.add_edge("analyze", "requirements")
    builder.add_conditional_edges("requirements", _next, {"placement": "placement", "delegate": "delegate"})
    builder.add_conditional_edges("placement", _next, {"placement": "placement", "delegate": "delegate"})
    builder.add_conditional_edges(
        "delegate", lambda state: "delegate" if state.get("pending") else "gate", ["delegate", "gate"]
    )
    builder.add_edge("gate", "sandbox")
    builder.add_conditional_edges(
        "sandbox",
        _next,
        {"delegate": "delegate", "confirm": "confirm", "approve": "approve", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "confirm", _next, {"delegate": "delegate", "approve": "approve", "finalize": "finalize"}
    )
    builder.add_edge("approve", "finalize")
    builder.add_conditional_edges("finalize", _next, {"summarize": "summarize", "delegate": "delegate"})
    for terminal in ("summarize", "chat", "review_only", "assess", "tf_plan"):
        builder.add_edge(terminal, END)
    return builder.compile(checkpointer=checkpointer)


def _next(state: RunState) -> str:
    return str(state.get("next") or "end")


__all__ = ["LangGraphRuntime", "build_graph", "initial_state"]
