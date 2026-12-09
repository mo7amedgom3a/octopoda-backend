"""What the MCP server needs: the shared tool layer, tenancy resolution, the org directory and audit.

MCP-local DTOs only; ``adapters/agents_adapter.py`` translates the agents module's
``AgentToolsPort``. Tenancy is resolved by the API layer (bearer token → architecture → actor).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext, Principal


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


@dataclass(frozen=True, slots=True)
class ArchitectureSummary:
    """One architecture as an external agent sees it (public ids, no internal UUIDs)."""

    architecture_id: str  # arc_...
    name: str
    project_id: str  # prj_...
    project_name: str
    region: str
    environment: str


@dataclass(frozen=True, slots=True)
class OrganizationArchitectures:
    """The visible architectures of one organization (already tenant-filtered)."""

    org_id: UUID
    slug: str
    name: str
    architectures: tuple[ArchitectureSummary, ...]


class ProposalCache(Protocol):
    """Remembers ``propose_changes`` results so a client retry returns the same proposal."""

    async def get(self, org_id: UUID, key: str) -> dict[str, Any] | None: ...

    async def put(self, org_id: UUID, key: str, *, request_hash: str, response: dict[str, Any]) -> None: ...


class ArchitectureCatalog(Protocol):
    """Org-wide read for ``list_architectures``: caller-scoped, never cross-tenant."""

    async def list_visible(self, principal: Principal) -> list[OrganizationArchitectures]:
        """Every organization the principal can read, with its non-archived architectures."""
        ...


__all__ = [
    "ArchitectureCatalog",
    "ArchitectureResolver",
    "ArchitectureSummary",
    "ArchitectureTarget",
    "McpTool",
    "McpToolResult",
    "OrganizationArchitectures",
    "ProposalCache",
    "ToolProvider",
]
