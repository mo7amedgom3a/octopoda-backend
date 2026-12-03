"""``AgentToolsPort``: one tool call outside an agent run (MCP clients).

Same ``ToolBox`` as agent runs, so the allowlist, scoping, redaction and the ``agents.tool_calls``
record are identical; ``session_id``/``run_id`` stay null for external clients. Nothing is
streamed (an MCP call is request/response). The caller commits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from app.modules.agents.application.tools import TOOL_SPECS, ToolBox, ToolScope
from app.modules.agents.domain.entities import ToolCall
from app.modules.agents.domain.repositories import ToolCallRepository
from app.modules.agents.domain.value_objects import PolicyDecision, ToolCallStatus
from app.modules.agents.ports.inbound import ToolDescriptor, ToolInvocation, ToolInvocationResult
from app.modules.agents.ports.outbound import JsonDict, ToolBackends
from app.shared.authz import ActorContext
from app.shared.vocabulary import ActorRef, ActorType


@dataclass(slots=True)
class _RecordingChannel:
    org_id: UUID
    actor: ActorRef
    calls: ToolCallRepository
    last: JsonDict = field(default_factory=dict)

    async def tool_started(self, call_id: UUID, name: str, arguments: JsonDict) -> None:
        return None

    async def tool_progress(self, call_id: UUID, data: JsonDict) -> None:
        return None  # an MCP call is request/response: nothing streams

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
    ) -> None:
        self.last = {"id": call_id, "ok": ok, "denied": denied, "latencyMs": latency_ms}
        await self.calls.insert(
            ToolCall(
                id=call_id,
                org_id=self.org_id,
                actor=self.actor,
                tool=name,
                args=arguments,
                result=result,
                status=ToolCallStatus.DENIED
                if denied
                else (ToolCallStatus.OK if ok else ToolCallStatus.ERROR),
                policy_decision=PolicyDecision.DENY if denied else PolicyDecision.ALLOW,
                latency_ms=latency_ms,
            )
        )

    async def cancelled(self) -> bool:
        return False


class ToolGateway:
    def __init__(self, backends: ToolBackends, calls: ToolCallRepository) -> None:
        self._backends = backends
        self._calls = calls

    def tools(self) -> tuple[ToolDescriptor, ...]:
        return tuple(
            ToolDescriptor(
                name=spec.name, description=spec.description, parameters=spec.parameters, writes=spec.writes
            )
            for spec in TOOL_SPECS
        )

    async def invoke(self, invocation: ToolInvocation) -> ToolInvocationResult:
        actor = external_actor(invocation.actor, invocation.client, invocation.origin)
        channel = _RecordingChannel(org_id=invocation.org_id, actor=actor.actor, calls=self._calls)
        toolbox = ToolBox(
            ToolScope(
                org_id=invocation.org_id,
                architecture_id=invocation.architecture_id,
                architecture=invocation.architecture_slug,
                agent_actor=actor,
                project_id=invocation.project_id,
                origin=invocation.origin,
            ),
            self._backends,
            channel,
        )
        result = await toolbox.call(invocation.tool, **invocation.arguments)
        return ToolInvocationResult(
            ok=bool(channel.last.get("ok")),
            denied=bool(channel.last.get("denied")),
            result=result,
            tool_call_id=channel.last["id"],
            latency_ms=int(channel.last.get("latencyMs", 0)),
        )


def external_actor(person: ActorContext, client: str | None, origin: str) -> ActorContext:
    """An external agent acts as an agent, under the caller's identity, role and token scopes."""
    return ActorContext(
        actor=ActorRef(
            type=ActorType.AGENT,
            id=person.actor.id,
            name=person.actor.name,
            client=(client or origin)[:64],
            token_id=person.token_id,
        ),
        org_id=person.org_id,
        org_slug=person.org_slug,
        role=person.role,
        scopes=person.scopes,
        project_ids=person.project_ids,
        token_id=person.token_id,
    )


__all__ = ["ToolGateway", "external_actor"]
