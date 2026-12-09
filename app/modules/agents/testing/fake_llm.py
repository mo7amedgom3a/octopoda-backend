"""A scripted chat model, so the LangGraph runtime runs in a unit test without a provider.

``ScriptedRouter`` hands every agent the same ``ScriptedChatModel``. Its ``responder`` sees the
messages (and whether tools are bound) and returns an ``AIMessage``; ``contract_responder`` plays a
sensible model for each prompt of the graph (router, chat tool loop, IaC design, curation,
summary), deriving its answers from the deterministic intent parser. Every reply carries
``usage_metadata`` so metering is exercised, and streaming yields word chunks.

``seen`` records every prompt sent, so safety tests can assert what reached "the model".
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import ConfigDict, Field

from app.modules.agents.application.catalog import route
from app.modules.agents.application.skills.iac import plan
from app.modules.agents.application.skills.intent import parse

Responder = Callable[[list[BaseMessage], bool], AIMessage]
_WORD = re.compile(r"\S+\s*")


class ScriptedChatModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    responder: Responder
    seen: list[list[BaseMessage]] = Field(default_factory=list)
    tools_bound: bool = False

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ScriptedChatModel:
        return self.model_copy(update={"tools_bound": bool(tools), "seen": self.seen})

    def _reply(self, messages: list[BaseMessage]) -> AIMessage:
        self.seen.append(list(messages))
        reply = self.responder(list(messages), self.tools_bound)
        if reply.usage_metadata is None:
            size = sum(len(str(message.content)) for message in messages) // 4
            out = len(str(reply.content)) // 4 + 1
            reply.usage_metadata = {"input_tokens": size, "output_tokens": out, "total_tokens": size + out}
        return reply

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._reply(messages))])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        yield from _chunks(self._reply(messages))

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        for chunk in _chunks(self._reply(messages)):
            yield chunk


def _chunks(reply: AIMessage) -> Iterator[ChatGenerationChunk]:
    words = _WORD.findall(str(reply.content)) or [""]
    for index, word in enumerate(words):
        last = index == len(words) - 1
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content=word,
                tool_call_chunks=[
                    {"name": call["name"], "args": json.dumps(call["args"]), "id": call["id"], "index": n}
                    for n, call in enumerate(reply.tool_calls)
                ]
                if last
                else [],
                usage_metadata=reply.usage_metadata if last else None,
            )
        )


class ScriptedRouter:
    """``ModelRouter`` returning one scripted model for every agent."""

    def __init__(self, responder: Responder | None = None, *, configured: bool = True) -> None:
        self.model = ScriptedChatModel(responder=responder or contract_responder)
        self._configured = configured

    @property
    def configured(self) -> bool:
        return self._configured

    def name_for(self, agent: str) -> str:
        return "scripted/model"

    def model_for(self, agent: str) -> BaseChatModel | None:
        return self.model if self._configured else None

    @property
    def seen(self) -> list[list[BaseMessage]]:
        return self.model.seen


def _system(messages: list[BaseMessage]) -> str:
    return str(messages[0].content) if messages else ""


def _latest_request(messages: list[BaseMessage]) -> str:
    text = str(messages[-1].content)
    for marker in ("Latest message:\n", "Request:\n"):
        if marker in text:
            return text.split(marker, 1)[1].split("\n\n<", 1)[0]
    return text


def contract_responder(messages: list[BaseMessage], tools: bool) -> AIMessage:  # noqa: PLR0911 - one branch per prompt
    """A well-behaved model for each node of the graph."""
    system = _system(messages)
    request = _latest_request(messages)
    intent = parse(request)
    if "A1 planner's router" in system:
        change = intent.change and not intent.question
        steps = route(intent) if change else []
        return AIMessage(content=json.dumps({"change": change, "steps": steps, "rationale": "scripted"}))
    if "A2 co-pilot" in system:
        if tools and not any(isinstance(message, ToolMessage) for message in messages):
            return AIMessage(
                content="Let me look. ",
                tool_calls=[{"name": "get_architecture", "args": {}, "id": "call-1", "type": "tool_call"}],
            )
        return AIMessage(
            content="Your architecture has the components listed above, and no change is needed."
        )
    if "A3 architect" in system:
        decls, edges = plan(intent, [])
        return AIMessage(
            content=json.dumps(
                {
                    "declarations": [
                        {"alias": d.alias, "handle": d.handle, "parent": d.parent, "attrs": d.attrs}
                        for d in decls
                    ],
                    "edges": [{"source": e.source, "target": e.target, "intent": e.intent} for e in edges],
                    "rationale": "scripted design",
                }
            )
        )
    if "preparing to design a workload" in system:
        return AIMessage(
            content=json.dumps(
                {
                    "findings": "A scripted reading of the repository.",
                    "questions": [
                        {"id": "users", "prompt": "How many shoppers visit in a month?", "options": []},
                        {
                            "id": "payments",
                            "prompt": "Should customers pay online?",
                            "options": [
                                {"id": "on_delivery", "label": "Cash on delivery"},
                                {"id": "online", "label": "Online card payments"},
                            ],
                            "recommended": "on_delivery",
                        },
                    ],
                }
            )
        )
    if "deterministic analysis below found candidate changes" in system:
        return AIMessage(content=json.dumps({"keep": list(range(100)), "advice": []}))
    if "A7 import classifier" in system:
        return AIMessage(content=json.dumps({"items": []}))
    return AIMessage(content="Here is what I did: one proposal is ready for your review in the studio.")


__all__ = ["ScriptedChatModel", "ScriptedRouter", "contract_responder"]
