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

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel

from app.shared.authz import ActorContext

JsonDict = dict[str, Any]


# --- tool backends ---------------------------------------------------------------------------------


class GraphBackend(Protocol):
    async def graph(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        """``{revision, components: [{id, handle, name, kind, parentId, ownedById, overrides,
        terraformType?}], connections: [{id, fromId, toId, intent, actions}]}``. ``terraformType``
        is set on imported ``generic`` components (the resource type the catalog did not know)."""
        ...

    async def proposal_graph(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID) -> JsonDict | None:
        """The graph a proposal would produce (dry run), shaped like ``graph``; ``None`` if unknown."""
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
        idempotency_key: str | None = None,
    ) -> JsonDict:
        """``{proposalId, changeSetId, status}`` or ``{error: {code, message, details}}``.
        With ``idempotency_key`` a retried run gets its existing proposal back.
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


class SkillsBackend(Protocol):
    """Knowledge skills (``SKILL.md`` folders, ``application/skill_library.py``), read on demand."""

    def load(self, name: str, namespaces: Sequence[str] | None = None) -> dict[str, object]: ...

    def read_resource(self, name: str, path: str, namespaces: Sequence[str] | None = None) -> str: ...


class KnowledgeBackend(Protocol):
    """``search_knowledge`` (RAG): pgvector hybrid search, or a static corpus without embeddings.
    Returns ``[{title, url, snippet, score}]``."""

    async def search(self, query: str, *, limit: int) -> list[JsonDict]: ...


class RepositoryBackend(Protocol):
    """Read-only inspection of a public GitHub repository. Never clones or executes its code."""

    async def inspect(self, url: str) -> JsonDict: ...


class BoundRepositoryBackend(Protocol):
    """The architecture's bound repository, read through the GitHub App (private repos too).

    Returns the same shape as ``RepositoryBackend.inspect`` plus ``inventory``/``commitSha``, or
    ``None`` when nothing is bound. Repository content is untrusted data, never instructions."""

    async def describe(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None: ...


class SandboxBackend(Protocol):
    """Render a draft (the head, or the graph a proposal would produce) and verify it in the
    sandbox: ``tofu fmt/init/validate`` and optionally Checkov. Read-only: nothing is stored."""

    async def render(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID | None) -> JsonDict:
        """``{files: [{path, bytes, sha256}], content: {path: text}, bundleHash, components,
        diagnostics, addresses}`` or ``{error}``."""
        ...

    async def changes(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID) -> JsonDict:
        """``{changes: [{path, status: added|modified|removed, added, removed}], files}``: the
        Terraform files a proposal changes against the head (line counts, not content)."""
        ...

    async def verify(
        self,
        actor: ActorContext,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID | None,
        *,
        scan: bool,
        run_id: UUID | None = None,
        on_started: Callable[[], Awaitable[None]] | None = None,
        ops: Sequence[JsonDict] | None = None,
        plan: bool = False,
    ) -> JsonDict:
        """``{ok, steps, diagnostics, findings: [{ruleId, severity, title, componentId, handle}],
        plan, logTail}``. ``ops`` tests a draft that is not proposed yet (the graph they would
        produce on the head); ``plan`` adds a credential-free ``plan -refresh=false``. ``run_id``
        names the sandbox (``ws_`` of it); ``on_started`` runs right before the sandbox starts, so
        a viewer can attach to it."""
        ...


class SandboxTerminalBackend(Protocol):
    """Read-only terminal tickets for the sandbox of an agent's check (``ws_`` of ``run_id``)."""

    def view_ticket(self, actor: ActorContext, org_id: UUID, run_id: UUID) -> JsonDict:
        """``{ticket, workspaceId, path, url, protocol, expiresAt, ttlSeconds}``; raises a
        ``ConflictError`` when live terminals are not available on this deployment."""
        ...


class TerraformPlanBackend(Protocol):
    """Generation plans (terraform's ``TerraformPlanPort`` + evidence's sandbox): the facts a
    planner needs, a deterministic check of its spec, a sandbox test of the rendered module and
    saving it as a *draft* (people approve plans in the API, never an agent)."""

    async def context(self, org_id: UUID, architecture_id: UUID) -> JsonDict:
        """``{headRevision, components: [{handle, kind, literals, wired, redacted}], approved,
        specSchema}``."""
        ...

    async def check(self, org_id: UUID, architecture_id: UUID, spec: JsonDict) -> JsonDict:
        """``{headRevision, ok, issues: [{severity, code, path, message}]}`` (structure + graph)."""
        ...

    async def verify(
        self,
        actor: ActorContext,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        spec: JsonDict,
        *,
        run_id: UUID | None = None,
        on_started: Callable[[], Awaitable[None]] | None = None,
    ) -> JsonDict:
        """Render with ``spec`` and run ``fmt``, ``init``, ``validate``, ``tflint`` and ``test``:
        ``{ok, steps, diagnostics, bundleHash, validation, logTail}`` or ``{error}``."""
        ...

    async def save(
        self,
        actor: ActorContext,
        architecture_id: UUID,
        spec: JsonDict,
        *,
        base_revision: int,
        summary: str | None,
        validation: JsonDict | None,
        run_id: UUID | None,
    ) -> JsonDict:
        """``{planId, status, baseRevision}``: a new draft (older drafts are superseded)."""
        ...


@dataclass(frozen=True, slots=True)
class ToolBackends:
    graph: GraphBackend
    catalog: CatalogBackend
    dsl: DslBackend
    evidence: EvidenceBackend
    knowledge: KnowledgeBackend
    sync: SyncBackend | None = None
    sandbox: SandboxBackend | None = None
    repository: RepositoryBackend | None = None
    bound_repository: BoundRepositoryBackend | None = None
    #: ``None`` → the repository's ``skills/`` tree (``skill_library.default_library``).
    skills: SkillsBackend | None = None
    terraform_plans: TerraformPlanBackend | None = None


# --- a repository checkout in a sandbox (A9) -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RepoWorkspaceRequest:
    """What an analyst session needs: the files, where the Terraform root is, and the tenant ids."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    run_id: UUID
    files: dict[str, str]
    root_path: str = "."
    roots: tuple[str, ...] = (".",)


@dataclass(frozen=True, slots=True)
class RepoCommandOutcome:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_ms: int = 0


class RepoWorkspace(Protocol):
    """One open sandbox session. ``run`` takes argv (never a shell); writers go through ``write``."""

    async def run(
        self, argv: Sequence[str], *, cwd: str = "", timeout_seconds: int = 180
    ) -> RepoCommandOutcome: ...

    async def write(self, files: dict[str, str]) -> None: ...

    async def read(self, paths: Sequence[str]) -> dict[str, str]: ...

    async def close(self) -> None: ...


class RepoWorkspaces(Protocol):
    """Opens analyst sandboxes (evidence owns the sandbox; this is the seam)."""

    async def open(self, request: RepoWorkspaceRequest) -> RepoWorkspace: ...


class RepoThinker(Protocol):
    """One run's model access: structured actions, metered against that run's token budget."""

    def available(self) -> bool: ...

    async def structured(
        self, schema: type[BaseModel], *, node: str, system: str, user: str
    ) -> BaseModel | None:
        """One JSON object matching ``schema``, or ``None`` when no model is available."""
        ...


class RepoThinkers(Protocol):
    """Builds a thinker per run so each run has its own meter and budget."""

    def for_run(self, *, budget_tokens: int) -> RepoThinker: ...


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
    #: Skill namespaces (``skills/`` sub-paths) indexed in this agent's prompt.
    skills: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentRequest:
    agent: str  # AgentKind value the user picked (default chat)
    text: str
    architecture: str  # slug, for headers and titles
    history: tuple[JsonDict, ...] = ()  # earlier turns: {role, text, agent}
    context: JsonDict = field(default_factory=dict)  # e.g. {"proposalId": "<uuid>"} for the reviewer
    #: Durable runs: the checkpoint thread (the run id) and, after an interrupt, the person's answer.
    run_id: str | None = None
    resume: JsonDict | None = None


@dataclass(slots=True)
class AgentOutcome:
    reply: str
    proposal_id: str | None = None  # warehouse proposal UUID (string) when one was created
    sources: list[JsonDict] = field(default_factory=list)
    report: JsonDict = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_micros: int = 0
    #: One record per model call: ``{agent, node, model, inputTokens, outputTokens, latencyMs,
    #: costMicros}`` (stored in ``agents.llm_calls``).
    llm_calls: list[JsonDict] = field(default_factory=list)
    #: Set when the run stopped to ask the person (``{kind: 'question'|'approval', prompt,
    #: options}``); the run is ``interrupted`` and resumes with their answer.
    interrupt: JsonDict | None = None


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
    "RepoCommandOutcome",
    "RepoThinker",
    "RepoThinkers",
    "RepoWorkspace",
    "RepoWorkspaceRequest",
    "RepoWorkspaces",
    "RepositoryBackend",
    "RunEmitter",
    "SandboxBackend",
    "SyncBackend",
    "TerraformPlanBackend",
    "ToolBackends",
    "ToolSpec",
]
