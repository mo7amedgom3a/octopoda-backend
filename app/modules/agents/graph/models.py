"""How the graph calls models: routing per agent, metering, budget, streaming, structured output.

``Thinker`` is the only place a node talks to a model. A call returns ``None`` (never raises) when
there is no model for the agent, the run is out of budget, or the provider failed: every node has a
deterministic fallback (``application/skills``), so a run always finishes. Cancellation and graph
interrupts are never swallowed.

Structured output is JSON in text, validated with pydantic and retried once with the validation
error. That works with every OpenAI-compatible model behind the gateway (tool-calling support
varies), and a scripted fake model can drive it in tests.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, TypeVar, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage
from langgraph.errors import GraphBubbleUp
from pydantic import BaseModel, ValidationError

from app.core.logging import get_logger
from app.modules.agents.application.budget import RunMeter
from app.modules.agents.application.tools import RunCancelledError
from app.modules.agents.graph.prompts import prompt
from app.modules.agents.ports.outbound import JsonDict, RunEmitter

log = get_logger(__name__)

Schema = TypeVar("Schema", bound=BaseModel)
_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_PASS_THROUGH = (RunCancelledError, GraphBubbleUp, asyncio.CancelledError)


class ModelRouter(Protocol):
    """Which chat model thinks for an agent (``infrastructure.llm.GatewayModelRouter``)."""

    @property
    def configured(self) -> bool: ...

    def name_for(self, agent: str) -> str: ...

    def model_for(self, agent: str) -> BaseChatModel | None: ...


class Thinker:
    def __init__(self, router: ModelRouter, meter: RunMeter, emit: RunEmitter) -> None:
        self.router = router
        self.meter = meter
        self.emit = emit

    def available(self, agent: str) -> bool:
        return not self.meter.exhausted and self.router.model_for(agent) is not None

    async def complete(
        self,
        *,
        agent: str,
        node: str,
        messages: Sequence[BaseMessage],
        tools: Sequence[JsonDict] | None = None,
        on_token: Callable[[str], Awaitable[None]] | None = None,
    ) -> AIMessage | None:
        """One model call. With ``on_token`` the reply is streamed chunk by chunk."""
        model = None if self.meter.exhausted else self.router.model_for(agent)
        if model is None:
            if self.meter.exhausted:
                await self.emit.node("budget", agent=agent, detail={"used": self.meter.used})
            return None
        runnable: Any = model.bind_tools(list(tools)) if tools else model
        payload = plain_messages(messages)
        started = time.monotonic()
        try:
            if on_token is None:
                message = cast(AIMessage, await runnable.ainvoke(payload))
            else:
                message = await self._stream(runnable, payload, on_token)
        except _PASS_THROUGH:
            raise
        except Exception as exc:  # noqa: BLE001 - a provider failure falls back to the skills
            log.warning("agents.model_failed", agent=agent, node=node, error=str(exc)[:300])
            await self.emit.node(
                "model_error", agent=agent, detail={"node": node, "error": type(exc).__name__}
            )
            return None
        usage = getattr(message, "usage_metadata", None) or {}
        self.meter.record(
            agent=agent,
            node=node,
            model=self.router.name_for(agent),
            input_tokens=int(usage.get("input_tokens") or _estimate(messages)),
            output_tokens=int(usage.get("output_tokens") or len(text_of(message)) // 4),
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return message

    async def _stream(
        self, runnable: Any, messages: Sequence[BaseMessage], on_token: Callable[[str], Awaitable[None]]
    ) -> AIMessage:
        merged: AIMessageChunk | None = None
        async for chunk in runnable.astream(list(messages)):
            merged = chunk if merged is None else merged + chunk
            piece = text_of(chunk)
            if piece:
                await on_token(piece)
        if merged is None:
            return AIMessage(content="")
        return AIMessage(
            content=merged.content,
            tool_calls=merged.tool_calls,
            usage_metadata=merged.usage_metadata,
        )

    async def structured(
        self,
        schema: type[Schema],
        *,
        agent: str,
        node: str,
        system: str,
        user: str,
    ) -> Schema | None:
        """Ask for one JSON object matching ``schema``; one repair try; ``None`` on failure."""
        shape = json.dumps(schema.model_json_schema(), separators=(",", ":"))
        messages: list[BaseMessage] = [
            SystemMessage(
                content=f"{prompt('system')}\n\n{system}\n\nReply with ONE JSON object only (no prose), "
                f"matching this JSON schema:\n{shape}"
            ),
            HumanMessage(content=user),
        ]
        for attempt in (1, 2):
            reply = await self.complete(agent=agent, node=node, messages=messages)
            if reply is None:
                return None
            raw = text_of(reply)
            try:
                return schema.model_validate(parse_json(raw))
            except (ValueError, ValidationError) as exc:
                if attempt == 2:  # noqa: PLR2004
                    await self.emit.node("model_invalid", agent=agent, detail={"node": node})
                    return None
                messages += [
                    reply,
                    HumanMessage(
                        content=f"That was not valid: {str(exc)[:600]}\nReply with the JSON object only."
                    ),
                ]
        return None


def plain_messages(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """Workers AI's compat endpoint only accepts string content; the agents only use the text."""
    return [
        message
        if isinstance(message.content, str)
        else message.model_copy(update={"content": text_of(message)})
        for message in messages
    ]


def text_of(message: BaseMessage | AIMessageChunk) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(
        part.get("text", "") if isinstance(part, dict) else str(part)
        for part in content
        if not isinstance(part, dict) or part.get("type", "text") == "text"
    )


def parse_json(raw: str) -> Any:
    """The JSON object in a model reply (bare, fenced, or embedded in prose)."""
    text = raw.strip()
    if match := _JSON_BLOCK.search(text):
        text = match.group(1)
    elif not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("no JSON object in the reply")
        text = text[start : end + 1]
    return json.loads(text)


def _estimate(messages: Sequence[BaseMessage]) -> int:
    return sum(len(text_of(message)) for message in messages) // 4


__all__ = ["ModelRouter", "Thinker", "parse_json", "plain_messages", "text_of"]
