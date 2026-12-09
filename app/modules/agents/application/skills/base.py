"""Shared plumbing of the agent skills: run context, drafts, streamed text.

A specialist returns a ``Draft`` (ops + notes); only ``reviewer.finalize`` proposes, after the
A6 gate. That is how the planner merges several specialists into **one** proposal, in both
runtimes: ``mock`` runs the skills alone, ``langgraph`` runs them as the deterministic half of each
agent (candidates, validation, fallbacks) around the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.agents.ports.outbound import AgentRequest, AgentTools, JsonDict, RunEmitter

_CHUNK = re.compile(r"\S+\s*")
WORDS_PER_TOKEN_EVENT = 6


@dataclass(slots=True)
class Draft:
    agent: str
    ops: list[JsonDict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what was changed and why (markdown bullets)
    #: ``ops`` index → the note it implements; a note disappears when the reviewer drops its ops.
    op_notes: dict[int, str] = field(default_factory=dict)
    advice: list[str] = field(default_factory=list)  # recommendations without an op
    destructive: bool = False  # the request explicitly asked to remove things
    base_revision: int | None = None
    data: JsonDict = field(default_factory=dict)  # per-agent report details


@dataclass(slots=True)
class SkillContext:
    request: AgentRequest
    tools: AgentTools
    emit: RunEmitter
    reply: list[str] = field(default_factory=list)
    sources: list[JsonDict] = field(default_factory=list)
    report: JsonDict = field(default_factory=dict)
    _graph: JsonDict | None = None
    _repository: JsonDict | None = None
    #: The run's sandbox scan of the head (``skills.scan``), shared by the specialists.
    _scan: tuple[list[JsonDict], JsonDict] | None = None

    async def call(self, name: str, **arguments: Any) -> JsonDict:
        return await self.tools.call(name, **arguments)

    async def step(self, node: str, agent: str, **detail: Any) -> None:
        await self.emit.node(node, agent=agent, detail=detail or None)

    async def say(self, text: str) -> None:
        """Stream ``text`` as token chunks and keep it for the final message."""
        words = _CHUNK.findall(text)
        for start in range(0, len(words), WORDS_PER_TOKEN_EVENT):
            await self.emit.token("".join(words[start : start + WORDS_PER_TOKEN_EVENT]))
        self.reply.append(text)

    async def graph(self) -> JsonDict:
        if self._graph is None:
            result = await self.call("get_architecture")
            self._graph = (
                result if "error" not in result else {"revision": 0, "components": [], "connections": []}
            )
        return self._graph

    def forget_graph(self) -> None:
        """Drop the cached head (and its scan): the next read sees the architecture as it is now."""
        self._graph = None
        self._scan = None

    async def inspect_repository(self, url: str | None = None) -> JsonDict:
        """Inspect the repo once (the bound one when ``url`` is empty) and keep a compact summary."""
        if self._repository is None:
            self._repository = await self.call("inspect_github_repository", url=url or "")
            if "error" in self._repository:
                self.report["repositoryError"] = self._repository["error"]
            else:
                profile = self._repository.get("profile") or {}
                summary = {
                    "fullName": self._repository.get("fullName"),
                    "url": self._repository.get("url"),
                    "overview": profile.get("overview"),
                    "technologies": profile.get("technologies", []),
                    "frameworks": profile.get("frameworks", []),
                    "databases": profile.get("databases", []),
                    "assetDirectories": profile.get("assetDirectories", []),
                    "filesAnalyzed": [item.get("path") for item in self._repository.get("files", [])],
                    "warnings": self._repository.get("warnings", []),
                }
                inventory = self._repository.get("inventory") or {}
                if inventory:
                    summary["inventory"] = {
                        "summary": inventory.get("summary"),
                        "hasTerraform": inventory.get("hasTerraform"),
                        "stacks": [
                            {"type": item.get("type"), "root": item.get("root")}
                            for item in inventory.get("stacks") or []
                        ][:12],
                    }
                if self._repository.get("source") == "bound":
                    summary["source"] = "bound"
                    summary["commitSha"] = self._repository.get("commitSha")
                self.report["repository"] = summary
                source = {"title": str(summary["fullName"]), "url": str(summary["url"])}
                if source not in self.sources:
                    self.sources.append(source)
        return self._repository

    async def components(self) -> list[JsonDict]:
        return list((await self.graph()).get("components", []))

    async def by_id(self) -> dict[str, JsonDict]:
        return {component["id"]: component for component in await self.components()}


def update_op(component_id: str, key: str, value: Any) -> JsonDict:
    path = "/overrides/" + key.replace("~", "~0").replace("/", "~1")
    return {"op": "component.update", "targetId": component_id, "path": path, "value": value}


def money(cents: int | None) -> str:
    if cents is None:
        return "n/a"
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def bullet_list(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


__all__ = ["Draft", "SkillContext", "bullet_list", "money", "update_op"]
