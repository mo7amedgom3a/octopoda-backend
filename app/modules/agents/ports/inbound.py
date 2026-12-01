"""Public contract of the agents module for other modules: the **tool layer** as a port.

``mcp`` serves the same tools to external agents (Claude Code, Cursor) through this port, so there
is one allowlist, one implementation, one ``agents.tool_calls`` record and one "no apply" rule for
Octopoda's agents and external ones. The caller resolves tenancy (org, project, architecture)
and the actor first; the tool layer scopes every call to that architecture.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class ToolDescriptor:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema of the arguments
    writes: bool = False  # only propose_changes


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    actor: ActorContext  # the caller (person or token); proposals run under it, never more
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    architecture_slug: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    origin: str = "mcp"  # proposal origin / Sync Health adapter
    client: str | None = None  # e.g. 'claude-code' (from the MCP clientInfo)


@dataclass(frozen=True, slots=True)
class ToolInvocationResult:
    ok: bool
    denied: bool
    result: dict[str, Any]
    tool_call_id: UUID
    latency_ms: int


class AgentToolsPort(Protocol):
    def tools(self) -> tuple[ToolDescriptor, ...]: ...

    async def invoke(self, invocation: ToolInvocation) -> ToolInvocationResult: ...


__all__ = ["AgentToolsPort", "ToolDescriptor", "ToolInvocation", "ToolInvocationResult"]
