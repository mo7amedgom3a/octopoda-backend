"""What the agents module needs from the outside, and the **runtime seam**.

Two groups of Protocols:

1. **Tool backends** (``GraphBackend``, ``CatalogBackend``, ``DslBackend``, ``EvidenceBackend``,
   ``KnowledgeBackend``): implemented by ``adapters/`` over other modules' inbound ports. They
   return JSON-shaped dicts (UUIDs as strings) because that is what a tool hands a model.
2. **The runtime seam** (``AgentRuntime`` + ``AgentTools`` + ``RunEmitter``): how an agent thinks.
   ``mock/`` implements it with deterministic rules today; the LangGraph graphs implement the same
   Protocol later. Everything around it (API, sessions, transcript, tool recording, audit, WS
   events, proposals) stays unchanged when the runtime is swapped (``AGENTS_RUNTIME``).

An agent never applies: the only write tool is ``propose_changes`` and a person accepts the
proposal in the studio.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext

JsonDict = dict[str, Any]


# --- tool backends ---------------------------------------------------------------------------------


class GraphBackend(Protocol):
    async def graph(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        """``{revision, components: [{id, handle, name, kind, parentId, ownedById, overrides}],
        connections: [{id, fromId, toId, intent, actions}]}``."""
        ...

    async def validate(self, org_id: UUID, architecture_id: UUID, ops: Sequence[JsonDict]) -> JsonDict:
        """``{ok, currentRevision, issues: [{code, message, path}]}`` — a dry run, nothing written."""
        ...

    async def blast_radius(
        self, org_id: UUID, architecture_id: UUID, component_ids: Sequence[str]
    ) -> list[str]: ...

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str,
        ops: Sequence[JsonDict],
        source: str = "agent",
    ) -> JsonDict:
        """``{proposalId, changeSetId, status}`` or ``{error: {code, message, details}}``.
        ``source`` is ``agent`` (Octopoda's agents) or ``mcp`` (external agents): it sets the
        proposal's origin and the Sync Health adapter it is reported under."""
        ...


class CatalogBackend(Protocol):
    async def list_kinds(self) -> list[JsonDict]: ...

    async def get_kind(self, type_key: str) -> JsonDict | None: ...


class DslBackend(Protocol):
    async def print_head(self, org_id: UUID, architecture_id: UUID, *, name: str) -> JsonDict:
        """``{text, revision}``."""
        ...

    async def parse(self, text: str, *, name: str) -> JsonDict:
        """``{ok, diagnostics, components: [{handle, kind, typeKey, parent, line}], edges}``."""
        ...

    async def compile(self, org_id: UUID, architecture_id: UUID, text: str, *, name: str) -> JsonDict:
        """``{ok, baseRevision, ops, diagnostics: [{code, message, severity, line}], summary}``."""
        ...


class EvidenceBackend(Protocol):
    async def findings(self, org_id: UUID, architecture_id: UUID) -> list[JsonDict]: ...

    async def estimate(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None: ...

    async def proposal_cost(self, org_id: UUID, proposal_id: UUID) -> JsonDict | None: ...


class SyncBackend(Protocol):
    async def project_health(self, org_id: UUID, project_id: UUID) -> JsonDict:
        """``{status, checkedAt, adapters: [{component, status, reasons, lagSeconds, lastSuccessAt}]}``."""
        ...


class KnowledgeBackend(Protocol):
    """``search_knowledge`` (RAG). Mocked by a small static corpus until the embeddings exist."""

    async def search(self, query: str, *, limit: int) -> list[JsonDict]: ...


@dataclass(frozen=True, slots=True)
class ToolBackends:
    graph: GraphBackend
    catalog: CatalogBackend
    dsl: DslBackend
    evidence: EvidenceBackend
    knowledge: KnowledgeBackend
    sync: SyncBackend | None = None


# --- the runtime seam ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool as a model sees it (name, description, JSON-schema parameters). Versioned contract."""

    name: str
    description: str
    parameters: JsonDict
    writes: bool = False  # only propose_changes


@dataclass(frozen=True, slots=True)
class AgentSpec:
    kind: str  # AgentKind value
    code: str  # backlog id, e.g. 'A3'
    name: str
    description: str
    tools: tuple[str, ...]
    produces: str


@dataclass(frozen=True, slots=True)
class AgentRequest:
    agent: str  # AgentKind value the user picked (default chat)
    text: str
    architecture: str  # slug, for headers and titles
    history: tuple[JsonDict, ...] = ()  # earlier turns: {role, text, agent}
    context: JsonDict = field(default_factory=dict)  # e.g. {"proposalId": "<uuid>"} for the reviewer


@dataclass(slots=True)
class AgentOutcome:
    reply: str
    proposal_id: str | None = None  # warehouse proposal UUID (string) when one was created
    sources: list[JsonDict] = field(default_factory=list)
    report: JsonDict = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0


class AgentTools(Protocol):
    """The tools of one run, already scoped to its org/architecture and recorded."""

    specs: tuple[ToolSpec, ...]

    async def call(self, name: str, **arguments: Any) -> JsonDict:
        """Run a tool. Business errors come back as ``{"error": {code, message}}``; an unknown or
        forbidden tool is denied (and recorded) the same way. Raises only when the run was
        cancelled."""
        ...


class RunEmitter(Protocol):
    """Streams progress to the studio (WS ``agent.*`` events) and keeps the run alive."""

    async def node(self, name: str, *, agent: str, detail: JsonDict | None = None) -> None:
        """A step of the agent graph (``plan``, ``propose``, ``validate``, ``repair``, ``handoff``)."""
        ...

    async def token(self, text: str) -> None:
        """A chunk of the assistant reply."""
        ...


class AgentRuntime(Protocol):
    name: str  # 'mock' | 'langgraph'
    model: str  # stored on the run, e.g. 'mock/rules-v1'

    def agents(self) -> tuple[AgentSpec, ...]: ...

    async def run(self, request: AgentRequest, tools: AgentTools, emit: RunEmitter) -> AgentOutcome: ...


__all__ = [
    "AgentOutcome",
    "AgentRequest",
    "AgentRuntime",
    "AgentSpec",
    "AgentTools",
    "CatalogBackend",
    "DslBackend",
    "EvidenceBackend",
    "GraphBackend",
    "JsonDict",
    "KnowledgeBackend",
    "RunEmitter",
    "SyncBackend",
    "ToolBackends",
    "ToolSpec",
]
