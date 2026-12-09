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
from app.shared.vocabulary import ActorRef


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


__all__ = [
    "AgentToolsPort",
    "RepoAgentOutcome",
    "RepoAgentPort",
    "RepoAgentRequest",
    "RepoAgentStep",
    "RepoFileChange",
    "ToolDescriptor",
    "ToolInvocation",
    "ToolInvocationResult",
]


# --- the repository analyst (A9) ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RepoFileChange:
    path: str
    status: str  # added | modified | removed
    added: int = 0
    removed: int = 0


@dataclass(frozen=True, slots=True)
class RepoAgentStep:
    agent: str  # analyst | fixer | sandbox
    action: str
    detail: str = ""
    ok: bool = True


@dataclass(frozen=True, slots=True)
class RepoAgentRequest:
    """One repository checkout to analyse. The caller fetched it; the agent never re-downloads."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    actor: ActorRef
    repository: str  # owner/name
    ref: str  # the commit being analysed
    branch: str
    roots: tuple[str, ...] = (".",)
    files: dict[str, str] = field(default_factory=dict)
    tree: tuple[str, ...] = ()
    prior_error: str | None = None  # the plan failure of an earlier sync, if any
    budget_tokens: int = 40_000
    max_steps: int = 12
    max_fixes: int = 2


@dataclass(frozen=True, slots=True)
class RepoAgentOutcome:
    status: str  # clean | fixed | failed | skipped
    files: dict[str, str] | None = None
    changes: tuple[RepoFileChange, ...] = ()
    steps: tuple[RepoAgentStep, ...] = ()
    summary: str | None = None
    run_id: UUID | None = None
    error: dict[str, Any] | None = None


class RepoAgentPort(Protocol):
    """Analyse a repository checkout in a sandbox; fix what blocks a credential-free plan."""

    async def run(self, request: RepoAgentRequest) -> RepoAgentOutcome: ...


# --- agent runs started by another module (repository onboarding, git_integration G2) -------------


@dataclass(frozen=True, slots=True)
class AgentRunStart:
    """Start one agent run in a new session, as ``actor`` (who must be allowed to use the agents)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    architecture: str  # the architecture slug
    agent: str  # 'planner' | 'assess' | …
    text: str
    #: ``{"proposalId": "prp_…"}`` and/or ``{"onboarding": {"id": "onb_…"}}``
    context: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""
    title: str | None = None
    region: str | None = None
    client: str = "onboarding"


@dataclass(frozen=True, slots=True)
class AgentRunRef:
    session_id: UUID
    run_id: UUID


@dataclass(frozen=True, slots=True)
class AgentRunState:
    status: str  # running | succeeded | failed | interrupted | cancelled
    proposal_id: UUID | None = None
    report: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    reply: str | None = None


class AgentRunsPort(Protocol):
    async def start(self, actor: ActorContext, request: AgentRunStart) -> AgentRunRef: ...

    async def state(self, run_id: UUID) -> AgentRunState | None: ...
