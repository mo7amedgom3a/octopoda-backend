"""Compiled provider-backed LangGraph runtime."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from botocore.exceptions import BotoCoreError
from langgraph.graph import END, StateGraph

from app.core.config import Settings
from app.core.llm.bedrock_client import build_bedrock_runtime
from app.modules.agents.graph.nodes import (
    answer,
    compile_draft,
    finalize,
    load_context,
    plan,
    propose,
    repair,
    validate,
)
from app.modules.agents.graph.state import AgentState
from app.modules.agents.infrastructure.llm import LlmNotConfiguredError, build_chat_model
from app.modules.agents.mock.runtime import AGENT_SPECS
from app.modules.agents.ports.outbound import AgentOutcome, AgentRequest, AgentTools, RunEmitter

MAX_REPAIRS = 3


class LangGraphRuntime:
    name = "langgraph"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model = settings.openai_model or settings.planner_model_id or settings.llm_model
        self._chat = self._build_chat(settings)
        self._bedrock = self._build_bedrock(settings)

    def _build_chat(self, settings: Settings) -> Any | None:
        if (
            settings.openai_api_key
            or settings.openai_api_base
            or (settings.cloudflare_account_id and settings.cloudflare_gateway_id)
        ):
            try:
                return build_chat_model(settings)
            except LlmNotConfiguredError:
                return None
        return None

    def _build_bedrock(self, settings: Settings) -> Any | None:
        if settings.openai_api_key or settings.openai_api_base or self._chat is not None:
            return None
        if settings.planner_model_id or settings.bedrock_agent_id:
            try:
                return build_bedrock_runtime(settings.aws_region)
            except BotoCoreError:
                return None
        return None

    @property
    def configured(self) -> bool:
        return self._chat is not None or self._bedrock is not None

    async def _complete(self, prompt: str) -> str:
        if self._chat is not None:
            response = await self._chat.ainvoke(prompt)
            content = response.content
            if isinstance(content, str):
                return content
            return "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
        if self._bedrock is not None:
            model_id = self.settings.planner_model_id or self.settings.llm_model
            response = await asyncio.to_thread(
                self._bedrock.converse,
                modelId=model_id,
                messages=[{"role": "user", "content": [{"text": prompt}]}],
                inferenceConfig={"temperature": 0, "maxTokens": self.settings.llm_max_tokens},
            )
            output = response.get("output", {}).get("message", {}).get("content", [])
            return "".join(part.get("text", "") for part in output if isinstance(part, dict))
        raise RuntimeError("No LLM provider is configured")

    def agents(self):
        return AGENT_SPECS

    async def run(self, request: AgentRequest, tools: AgentTools, emit: RunEmitter) -> AgentOutcome:
        state: AgentState = {
            "request": {
                "agent": request.agent,
                "text": request.text,
                "architecture": request.architecture,
                "context": request.context,
            },
            "repair_attempts": 0,
            "sources": [],
            "report": {},
        }

        graph = _compile_graph(
            complete=self._complete,
            tools=tools,
            emit=emit,
        )
        try:
            state = await graph.ainvoke(state)
        except Exception as exc:
            await emit.node("fail", agent=request.agent, detail={"provider": exc.__class__.__name__})
            raise

        error = state.get("error")
        if error:
            raise RuntimeError(error["message"])
        return AgentOutcome(
            reply=str(state.get("reply", "")).strip(),
            proposal_id=state.get("proposal_id"),
            sources=list(state.get("sources", [])),
            report=dict(state.get("report", {})),
        )


def _compile_graph(
    *,
    complete: Callable[[str], Awaitable[str]],
    tools: AgentTools,
    emit: RunEmitter,
):
    builder = StateGraph(dict)

    async def load(state: dict[str, Any]) -> dict[str, Any]:
        return await load_context(state, tools=tools, emit=emit)

    async def planning(state: dict[str, Any]) -> dict[str, Any]:
        return await plan(state, provider=complete, emit=emit)

    async def answering(state: dict[str, Any]) -> dict[str, Any]:
        return await answer(state, provider=complete, emit=emit)

    async def drafting(state: dict[str, Any]) -> dict[str, Any]:
        return await propose(state, provider=complete, emit=emit)

    async def compiling(state: dict[str, Any]) -> dict[str, Any]:
        return await compile_draft(state, tools=tools, emit=emit)

    async def validating(state: dict[str, Any]) -> dict[str, Any]:
        return await validate(state, tools=tools, emit=emit)

    async def repairing(state: dict[str, Any]) -> dict[str, Any]:
        return await repair(state, provider=complete, tools=tools, emit=emit)

    async def finalizing(state: dict[str, Any]) -> dict[str, Any]:
        return await finalize(state, tools=tools, emit=emit)

    builder.add_node("load", load)
    builder.add_node("plan", planning)
    builder.add_node("answer", answering)
    builder.add_node("draft", drafting)
    builder.add_node("compile", compiling)
    builder.add_node("validate", validating)
    builder.add_node("repair", repairing)
    builder.add_node("finalize", finalizing)
    builder.set_entry_point("load")
    builder.add_edge("load", "plan")

    def route_after_plan(state: dict[str, Any]) -> str:
        agent = state["request"]["agent"]
        if agent in {"chat", "reviewer", "security"}:
            return "answer"
        return "draft"

    builder.add_conditional_edges("plan", route_after_plan)

    def route_after_validate(state: dict[str, Any]) -> str:
        if not state.get("diagnostics") and state.get("ops"):
            return "finalize"
        if state["repair_attempts"] < MAX_REPAIRS:
            return "repair"
        return "finalize"

    builder.add_edge("draft", "compile")
    builder.add_edge("compile", "validate")
    builder.add_conditional_edges("validate", route_after_validate)
    builder.add_edge("repair", "compile")
    builder.add_edge("answer", END)
    builder.add_edge("finalize", END)
    return builder.compile()
