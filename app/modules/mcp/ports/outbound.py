"""What the MCP server needs: the shared tool layer, tenancy resolution and audit.

MCP-local DTOs only; ``adapters/agents_adapter.py`` translates the agents module's
``AgentToolsPort``. Tenancy is resolved by the API layer (bearer token → architecture → actor).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class McpTool:
    name: str
    description: str
    parameters: dict[str, Any]
    writes: bool


@dataclass(frozen=True, slots=True)
class ArchitectureTarget:
    actor: ActorContext
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    slug: str


@dataclass(frozen=True, slots=True)
class McpToolResult:
    ok: bool
    denied: bool
    result: dict[str, Any]
    tool_call_id: UUID
    latency_ms: int


class ToolProvider(Protocol):
    def tools(self) -> tuple[McpTool, ...]: ...

    async def call(
        self, target: ArchitectureTarget, name: str, arguments: dict[str, Any], *, client: str | None
    ) -> McpToolResult: ...


class ArchitectureResolver(Protocol):
    async def resolve(self, architecture: str) -> ArchitectureTarget | None:
        """``arc_…`` → the caller's actor in that architecture's org, or ``None`` (not visible)."""
        ...


__all__ = ["ArchitectureResolver", "ArchitectureTarget", "McpTool", "McpToolResult", "ToolProvider"]
