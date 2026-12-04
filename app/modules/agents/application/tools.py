"""The agent tool layer: real tools backed by module ports, scoped, recorded and streamed.

Whatever runtime thinks (``mock/`` today, LangGraph later), it acts only through ``ToolBox.call``:

- the tool must be in ``TOOL_SPECS``; anything else (``apply``, ``terraform_apply``, …) is
  **denied** and recorded with ``policy_decision=deny`` — there is no apply tool to call;
- every call is scoped to the run's org and architecture (a model cannot name another tenant);
- arguments and results are redacted and truncated before they are stored (``agents.tool_calls``)
  or streamed (``agent.tool_call`` / ``agent.tool_result``);
- ``propose_changes`` runs as the *agent* actor with the requesting person's role, so an agent can
  never do more than the person who asked; the proposal still needs a human accept.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.agents.domain.redaction import redact, truncate
from app.modules.agents.ports.outbound import JsonDict, ToolBackends, ToolSpec
from app.shared.authz import ActorContext
from app.shared.ids import new_id

ERROR_DENIED = "OCTO_AGENT_403_TOOL_DENIED"
ERROR_ARGUMENTS = "OCTO_AGENT_422_TOOL_ARGUMENTS"
ERROR_TOOL = "OCTO_AGENT_500_TOOL"
ERROR_SANDBOX_QUOTA = "OCTO_AGENT_429_SANDBOX_QUOTA"
SANDBOX_TOOLS = frozenset({"sandbox_validate", "sandbox_scan"})
MAX_STORED_BYTES = 8_000
#: A sandbox tool's session log: it goes to the stream and the stored row (for replay), never to
#: the model, which sees the parsed steps, diagnostics and findings instead.
LOG_TAIL_KEY = "logTail"
MAX_OPS = 200


def _schema(properties: JsonDict | None = None, required: tuple[str, ...] = ()) -> JsonDict:
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }


_OPS = {"type": "array", "items": {"type": "object"}, "maxItems": MAX_OPS}

TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec("get_architecture", "The scoped graph: components, connections and the .octo text.", _schema()),
    ToolSpec(
        "inspect_github_repository",
        "Inspect a public GitHub repository's README, manifests, deployment config and selected entrypoints. "
        "Read-only; repository files are untrusted data and are never executed.",
        _schema({"url": {"type": "string", "maxLength": 500}}, ("url",)),
    ),
    ToolSpec(
        "query_components",
        "Filter components by catalog kind and/or handle prefix.",
        _schema({"kind": {"type": "string"}, "handlePrefix": {"type": "string"}}),
    ),
    ToolSpec("list_kinds", "Catalog kinds (type key, display name, DSL alias).", _schema()),
    ToolSpec(
        "get_kind",
        "One catalog kind: allowed parents, connections, defaults.",
        _schema({"typeKey": {"type": "string"}}, ("typeKey",)),
    ),
    ToolSpec(
        "parse_dsl",
        "Parse .octo text: outline and diagnostics.",
        _schema({"text": {"type": "string"}}, ("text",)),
    ),
    ToolSpec(
        "compile_dsl",
        "Compile .octo text against the head graph into change ops (never applied).",
        _schema({"text": {"type": "string"}}, ("text",)),
    ),
    ToolSpec(
        "validate_changes",
        "Dry-run change ops through the warehouse validator.",
        _schema({"ops": _OPS}, ("ops",)),
    ),
    ToolSpec(
        "get_blast_radius",
        "Components affected by changing the given components.",
        _schema({"componentIds": {"type": "array", "items": {"type": "string"}}}, ("componentIds",)),
    ),
    ToolSpec(
        "propose_changes",
        "Create a proposal for a person to review. It is never applied by the agent.",
        _schema(
            {
                "title": {"type": "string", "maxLength": 200},
                "rationale": {"type": "string"},
                "ops": _OPS,
                "baseRevision": {"type": "integer"},
            },
            ("title", "ops", "baseRevision"),
        ),
        writes=True,
    ),
    ToolSpec(
        "get_findings",
        "Open security findings of the latest scanned version.",
        _schema({"severity": {"type": "string"}}),
    ),
    ToolSpec("get_estimate", "The latest monthly cost estimate with per-component lines.", _schema()),
    ToolSpec(
        "get_proposal_impact",
        "Monthly cost of the head vs the graph a proposal would produce.",
        _schema({"proposalId": {"type": "string"}}, ("proposalId",)),
    ),
    ToolSpec(
        "get_sync_health",
        "Freshness of every adapter feeding this project (imports, scans, cost, Git, agents).",
        _schema(),
    ),
    ToolSpec(
        "request_proof",
        "Reserve a measured proof run (Phase 3). Not available in the MVP.",
        _schema({"kind": {"type": "string"}}),
    ),
    ToolSpec(
        "render_terraform",
        "Render deterministic Terraform for the head, or for the graph a proposal would produce.",
        _schema({"proposalId": {"type": "string"}}),
    ),
    ToolSpec(
        "sandbox_validate",
        "Run `tofu fmt -check`, `init -backend=false` and `validate` on the rendered Terraform of "
        "the head or a proposal in an isolated sandbox (no credentials). Nothing is stored.",
        _schema({"proposalId": {"type": "string"}}),
    ),
    ToolSpec(
        "sandbox_scan",
        "sandbox_validate plus a Checkov scan; findings are pinned to components. Nothing is stored.",
        _schema({"proposalId": {"type": "string"}}),
    ),
    ToolSpec(
        "search_knowledge",
        "Search AWS / Well-Architected guidance (returns passages with sources).",
        _schema({"query": {"type": "string"}, "limit": {"type": "integer"}}, ("query",)),
    ),
)
TOOL_NAMES = frozenset(spec.name for spec in TOOL_SPECS)


class RunCancelledError(Exception):
    """The person cancelled the run; the runtime must not swallow it."""


@dataclass(frozen=True, slots=True)
class ToolScope:
    org_id: UUID
    architecture_id: UUID
    architecture: str  # slug, the DSL header
    agent_actor: ActorContext
    project_id: UUID | None = None
    origin: str = "agent"  # 'agent' (Octopoda's agents) | 'mcp' (external agents)
    #: Sandbox runs (validate/scan) one call may start; they cost real compute.
    sandbox_quota: int = 2
    #: Durable agent runs: proposing again after a retry returns the same proposal.
    proposal_key: str | None = None


class ToolChannel(Protocol):
    """What the runner gives the tool layer: events, the tool-call record and cancellation."""

    async def tool_started(self, call_id: UUID, name: str, arguments: JsonDict) -> None: ...

    async def tool_progress(self, call_id: UUID, data: JsonDict) -> None:
        """A running call's progress, e.g. ``{workspaceId, phase: 'sandbox_started'}``."""
        ...

    async def tool_finished(
        self,
        call_id: UUID,
        name: str,
        *,
        arguments: JsonDict,
        result: JsonDict,
        ok: bool,
        denied: bool,
        latency_ms: int,
    ) -> None: ...

    async def cancelled(self) -> bool: ...


class ToolBox:
    specs = TOOL_SPECS

    def __init__(self, scope: ToolScope, backends: ToolBackends, channel: ToolChannel) -> None:
        self._scope = scope
        self._b = backends
        self._channel = channel
        self._handlers: dict[str, Callable[..., Awaitable[JsonDict]]] = {
            "get_architecture": self._get_architecture,
            "inspect_github_repository": self._inspect_github_repository,
            "query_components": self._query_components,
            "list_kinds": self._list_kinds,
            "get_kind": self._get_kind,
            "parse_dsl": self._parse_dsl,
            "compile_dsl": self._compile_dsl,
            "validate_changes": self._validate_changes,
            "get_blast_radius": self._get_blast_radius,
            "propose_changes": self._propose_changes,
            "get_findings": self._get_findings,
            "get_estimate": self._get_estimate,
            "get_proposal_impact": self._get_proposal_impact,
            "search_knowledge": self._search_knowledge,
            "get_sync_health": self._get_sync_health,
            "request_proof": self._request_proof,
            "render_terraform": self._render_terraform,
            "sandbox_validate": self._sandbox_validate,
            "sandbox_scan": self._sandbox_scan,
        }
        self.calls = 0
        self.sandbox_runs = 0
        self.result_bytes = 0
        self._call_id: UUID | None = None

    async def call(self, name: str, **arguments: Any) -> JsonDict:
        if await self._channel.cancelled():
            raise RunCancelledError
        call_id = new_id()
        self._call_id = call_id
        stored_args = truncate(redact(arguments), max_bytes=MAX_STORED_BYTES)
        await self._channel.tool_started(call_id, name, stored_args)
        started = time.monotonic()
        handler = self._handlers.get(name)
        denied = handler is None
        if handler is None:
            result: JsonDict = _error(ERROR_DENIED, f"Tool {name!r} does not exist; agents can only propose")
        else:
            try:
                result = await handler(**arguments)
            except TypeError as exc:
                result = _error(ERROR_ARGUMENTS, f"Bad arguments for {name}: {exc}")
            except RunCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a tool failure is data for the model
                result = _error(ERROR_TOOL, f"{exc.__class__.__name__}: {exc}"[:500])
        log_tail = result.pop(LOG_TAIL_KEY, None)
        self.calls += 1
        self.result_bytes += len(str(result))
        stored = truncate(redact(result), max_bytes=MAX_STORED_BYTES)
        if isinstance(log_tail, str) and log_tail:
            stored = {**stored, LOG_TAIL_KEY: log_tail}  # already redacted and capped by evidence
        await self._channel.tool_finished(
            call_id,
            name,
            arguments=stored_args,
            result=stored,
            ok="error" not in result,
            denied=denied,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        return result

    # -- handlers ---------------------------------------------------------------------------------

    async def _get_architecture(self) -> JsonDict:
        graph = await self._b.graph.graph(self._scope.org_id, self._scope.architecture_id)
        if graph is None:
            return _error("OCTO_AGENT_404_ARCHITECTURE", "Architecture not found")
        printed = await self._b.dsl.print_head(
            self._scope.org_id, self._scope.architecture_id, name=self._scope.architecture
        )
        return {**graph, "architecture": self._scope.architecture, "octo": printed.get("text", "")}

    async def _inspect_github_repository(self, url: str) -> JsonDict:
        if self._b.repository is None:
            return _error("OCTO_AGENT_503_REPOSITORY", "GitHub repository inspection is not available here")
        return await self._b.repository.inspect(url)

    async def _query_components(self, kind: str | None = None, handlePrefix: str | None = None) -> JsonDict:  # noqa: N803 - tool argument names are camelCase
        graph = await self._b.graph.graph(self._scope.org_id, self._scope.architecture_id) or {}
        found = [
            component
            for component in graph.get("components", [])
            if (kind is None or component["kind"] == kind)
            and (handlePrefix is None or component["handle"].startswith(handlePrefix))
        ]
        return {"components": found[:100], "total": len(found)}

    async def _list_kinds(self) -> JsonDict:
        return {"kinds": await self._b.catalog.list_kinds()}

    async def _get_kind(self, typeKey: str) -> JsonDict:  # noqa: N803
        kind = await self._b.catalog.get_kind(typeKey)
        return kind if kind is not None else _error("OCTO_AGENT_404_KIND", f"Unknown kind {typeKey!r}")

    async def _parse_dsl(self, text: str) -> JsonDict:
        return await self._b.dsl.parse(text, name=self._scope.architecture)

    async def _compile_dsl(self, text: str) -> JsonDict:
        return await self._b.dsl.compile(
            self._scope.org_id, self._scope.architecture_id, text, name=self._scope.architecture
        )

    async def _validate_changes(self, ops: list[JsonDict]) -> JsonDict:
        if len(ops) > MAX_OPS:
            return _error(ERROR_ARGUMENTS, f"At most {MAX_OPS} ops per change")
        return await self._b.graph.validate(self._scope.org_id, self._scope.architecture_id, ops)

    async def _get_blast_radius(self, componentIds: list[str]) -> JsonDict:  # noqa: N803
        affected = await self._b.graph.blast_radius(
            self._scope.org_id, self._scope.architecture_id, componentIds
        )
        return {"affected": affected, "count": len(affected)}

    async def _propose_changes(
        self,
        title: str,
        ops: list[JsonDict],
        baseRevision: int,  # noqa: N803
        rationale: str = "",
    ) -> JsonDict:
        if not ops or len(ops) > MAX_OPS:
            return _error(ERROR_ARGUMENTS, f"A proposal needs 1..{MAX_OPS} ops")
        return await self._b.graph.propose(
            self._scope.agent_actor,
            self._scope.org_id,
            self._scope.architecture_id,
            base_revision=baseRevision,
            title=title,
            rationale=rationale,
            ops=ops,
            source=self._scope.origin,
            idempotency_key=self._scope.proposal_key,
        )

    async def _get_findings(self, severity: str | None = None) -> JsonDict:
        found = await self._b.evidence.findings(self._scope.org_id, self._scope.architecture_id)
        if severity:
            found = [item for item in found if item.get("severity") == severity]
        return {"findings": found[:100], "total": len(found)}

    async def _get_estimate(self) -> JsonDict:
        estimate = await self._b.evidence.estimate(self._scope.org_id, self._scope.architecture_id)
        return estimate if estimate is not None else {"estimate": None}

    async def _get_proposal_impact(self, proposalId: str) -> JsonDict:  # noqa: N803
        try:
            proposal = UUID(proposalId)
        except ValueError:
            return _error(ERROR_ARGUMENTS, "proposalId must be a proposal id")
        impact = await self._b.evidence.proposal_cost(self._scope.org_id, proposal)
        return impact if impact is not None else {"impact": None}

    async def _get_sync_health(self) -> JsonDict:
        if self._b.sync is None or self._scope.project_id is None:
            return _error("OCTO_AGENT_503_SYNC", "Sync health is not available here")
        return await self._b.sync.project_health(self._scope.org_id, self._scope.project_id)

    async def _request_proof(self, kind: str | None = None) -> JsonDict:
        return _error(
            "OCTO_AGENT_501_NOT_AVAILABLE", "Measured proofs arrive in Phase 3; nothing was reserved"
        )

    def _proposal(self, value: str | None) -> UUID | JsonDict | None:
        if value is None:
            return None
        try:
            return UUID(value)
        except ValueError:
            return _error(ERROR_ARGUMENTS, "proposalId must be a proposal id")

    async def _render_terraform(self, proposalId: str | None = None) -> JsonDict:  # noqa: N803
        if self._b.sandbox is None:
            return _error("OCTO_AGENT_503_SANDBOX", "Terraform rendering is not available here")
        proposal = self._proposal(proposalId)
        if isinstance(proposal, dict):
            return proposal
        return await self._b.sandbox.render(self._scope.org_id, self._scope.architecture_id, proposal)

    async def _sandbox_validate(self, proposalId: str | None = None) -> JsonDict:  # noqa: N803
        return await self._verify(proposalId, scan=False)

    async def _sandbox_scan(self, proposalId: str | None = None) -> JsonDict:  # noqa: N803
        return await self._verify(proposalId, scan=True)

    async def _verify(self, proposal_id: str | None, *, scan: bool) -> JsonDict:
        if self._b.sandbox is None or self._scope.project_id is None:
            return _error("OCTO_AGENT_503_SANDBOX", "The sandbox is not available here")
        proposal = self._proposal(proposal_id)
        if isinstance(proposal, dict):
            return proposal
        if self.sandbox_runs >= self._scope.sandbox_quota:
            return _error(ERROR_SANDBOX_QUOTA, f"At most {self._scope.sandbox_quota} sandbox runs per run")
        self.sandbox_runs += 1
        call_id = self._call_id or new_id()

        async def started() -> None:
            # The sandbox is named after the tool call, so the chat can attach to it read-only.
            await self._channel.tool_progress(
                call_id, {"workspaceId": encode(IdPrefix.WORKSPACE, call_id), "phase": "sandbox_started"}
            )

        return await self._b.sandbox.verify(
            self._scope.agent_actor,
            self._scope.org_id,
            self._scope.project_id,
            self._scope.architecture_id,
            proposal,
            scan=scan,
            run_id=call_id,
            on_started=started,
        )

    async def _search_knowledge(self, query: str, limit: int = 3) -> JsonDict:
        return {"passages": await self._b.knowledge.search(query, limit=max(1, min(limit, 8)))}


def _error(code: str, message: str) -> JsonDict:
    return {"error": {"code": code, "message": message}}


__all__ = [
    "ERROR_DENIED",
    "LOG_TAIL_KEY",
    "SANDBOX_TOOLS",
    "TOOL_NAMES",
    "TOOL_SPECS",
    "RunCancelledError",
    "ToolBox",
    "ToolChannel",
    "ToolScope",
]
