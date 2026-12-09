"""Agents API schemas (camelCase at the edge, public ids)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.agents.domain.entities import AgentMessage, AgentRun, AgentSession, ToolCall
from app.modules.agents.ports.outbound import AgentSpec, ToolSpec

STREAM_EVENTS = [
    "agent.node",
    "agent.token",
    "agent.tool_call",
    "agent.tool_result",
    "agent.proposal",
    "agent.interrupt",
    "agent.done",
    "agent.error",
]


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class AgentSpecOut(ApiModel):
    kind: str
    code: str
    name: str
    description: str
    tools: list[str]
    produces: str

    @classmethod
    def of(cls, spec: AgentSpec) -> AgentSpecOut:
        return cls(
            kind=spec.kind,
            code=spec.code,
            name=spec.name,
            description=spec.description,
            tools=list(spec.tools),
            produces=spec.produces,
        )


class AgentToolSpecOut(ApiModel):
    name: str
    description: str
    parameters: dict[str, Any]
    writes: bool


class AgentCatalogOut(ApiModel):
    runtime: str
    model: str
    agents: list[AgentSpecOut]
    tools: list[AgentToolSpecOut]
    stream_events: list[str] = Field(default_factory=lambda: list(STREAM_EVENTS))

    @classmethod
    def of(
        cls, runtime: str, model: str, agents: tuple[AgentSpec, ...], tools: tuple[ToolSpec, ...]
    ) -> AgentCatalogOut:
        return cls(
            runtime=runtime,
            model=model,
            agents=[AgentSpecOut.of(spec) for spec in agents],
            tools=[
                AgentToolSpecOut(
                    name=tool.name,
                    description=tool.description,
                    parameters=tool.parameters,
                    writes=tool.writes,
                )
                for tool in tools
            ],
        )


class AgentStartSessionIn(ApiModel):
    architecture_id: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=200)
    client: str = Field(default="studio", max_length=64)


class AgentSendMessageIn(ApiModel):
    text: str = Field(min_length=1, max_length=8000)
    agent: str | None = Field(
        default=None,
        description="planner | chat (default) | iac | security | cost | reviewer | advisor | classifier",
    )
    context: dict[str, Any] | None = Field(default=None, description="e.g. {proposalId} for the reviewer")


class AgentResumeIn(ApiModel):
    answer: str | None = Field(
        default=None, max_length=8000, description="the answer to the agent's question"
    )
    approve: bool | None = Field(default=None, description="for an approval interrupt: go ahead or not")
    answers: dict[str, str | list[str]] | None = Field(
        default=None,
        description="for a choices interrupt: question id → the chosen option id(s)",
    )
    note: str | None = Field(default=None, max_length=1000, description="optional context with the choices")


class AgentSessionOut(ApiModel):
    id: str
    project_id: str
    architecture_id: str | None
    title: str | None
    client: str
    status: str
    tokens_used: int
    created_at: datetime
    updated_at: datetime
    stream_channel: str | None

    @classmethod
    def of(cls, session: AgentSession) -> AgentSessionOut:
        architecture = (
            encode(IdPrefix.ARCHITECTURE, session.architecture_id) if session.architecture_id else None
        )
        return cls(
            id=encode(IdPrefix.SESSION, session.id),
            project_id=encode(IdPrefix.PROJECT, session.project_id),
            architecture_id=architecture,
            title=session.state.get("title"),
            client=session.client,
            status=session.status.value,
            tokens_used=session.tokens_used,
            created_at=session.created_at,
            updated_at=session.updated_at,
            stream_channel=f"arch:{architecture}" if architecture else None,
        )


class AgentSessionPageOut(ApiModel):
    data: list[AgentSessionOut]
    next_cursor: str | None = None


class AgentMessageOut(ApiModel):
    id: str
    seq: int
    role: str
    text: str
    agent: str | None = None
    run_id: str | None = None
    proposal_id: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    #: The pending question/approval of an interrupted run, so a reloaded chat can offer the answer.
    interrupt: dict[str, Any] | None = None
    created_at: datetime

    @classmethod
    def of(cls, message: AgentMessage) -> AgentMessageOut:
        content = message.content
        interrupt = content.get("interrupt")
        return cls(
            id=encode(IdPrefix.MESSAGE, message.id),
            seq=message.seq,
            role=message.role.value,
            text=str(content.get("text", "")),
            agent=content.get("agent"),
            run_id=content.get("runId"),
            proposal_id=content.get("proposalId"),
            sources=list(content.get("sources") or []),
            interrupt=interrupt if isinstance(interrupt, dict) else None,
            created_at=message.created_at,
        )


class AgentToolCallOut(ApiModel):
    id: str
    run_id: str | None
    tool: str
    status: str
    policy_decision: str
    latency_ms: int | None
    args: dict[str, Any]
    result: dict[str, Any] | None
    created_at: datetime

    @classmethod
    def of(cls, call: ToolCall) -> AgentToolCallOut:
        return cls(
            id=encode(IdPrefix.TOOL_CALL, call.id),
            run_id=encode(IdPrefix.AGENT_RUN, call.run_id) if call.run_id else None,
            tool=call.tool,
            status=call.status.value,
            policy_decision=call.policy_decision.value,
            latency_ms=call.latency_ms,
            args=call.args,
            result=call.result,
            created_at=call.created_at,
        )


class AgentTerminalTicketOut(ApiModel):
    """Same shape as a scan's terminal ticket; the ticket is read-only (``mode: view``)."""

    ticket: str
    workspace_id: str
    path: str
    url: str | None
    protocol: str
    expires_at: datetime
    ttl_seconds: int

    @classmethod
    def of(cls, data: dict[str, Any]) -> AgentTerminalTicketOut:
        return cls(
            ticket=data["ticket"],
            workspace_id=data["workspaceId"],
            path=data["path"],
            url=data["url"],
            protocol=data["protocol"],
            expires_at=data["expiresAt"],
            ttl_seconds=data["ttlSeconds"],
        )


class AgentRunOut(ApiModel):
    id: str
    session_id: str
    agent: str
    model: str
    status: str
    proposal_id: str | None
    report: dict[str, Any] | None
    error: dict[str, Any] | None
    input_tokens: int
    output_tokens: int
    cost_micros: int = 0
    workflow_id: str | None = None
    started_at: datetime
    finished_at: datetime | None
    tool_calls: list[AgentToolCallOut] = Field(default_factory=list)

    @classmethod
    def of(cls, run: AgentRun, calls: tuple[ToolCall, ...] = ()) -> AgentRunOut:
        return cls(
            id=encode(IdPrefix.AGENT_RUN, run.id),
            session_id=encode(IdPrefix.SESSION, run.session_id),
            agent=run.agent,
            model=run.model,
            status=run.status.value,
            proposal_id=encode(IdPrefix.PROPOSAL, run.proposal_id) if run.proposal_id else None,
            report=run.report,
            error=run.error,
            input_tokens=run.input_tokens,
            output_tokens=run.output_tokens,
            cost_micros=run.cost_micros,
            workflow_id=run.workflow_id,
            started_at=run.started_at,
            finished_at=run.finished_at,
            tool_calls=[AgentToolCallOut.of(call) for call in calls if call.run_id == run.id],
        )


class AgentSessionDetailOut(ApiModel):
    session: AgentSessionOut
    messages: list[AgentMessageOut]
    runs: list[AgentRunOut]


class AgentMessageAcceptedOut(ApiModel):
    run: AgentRunOut
    stream_channel: str | None
    stream_events: list[str] = Field(default_factory=lambda: list(STREAM_EVENTS))
