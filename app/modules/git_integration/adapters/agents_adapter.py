"""The repository analyst, through the agents module's inbound port."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.modules.agents.ports.inbound import (
    AgentRunsPort,
    AgentRunStart,
    RepoAgentPort,
    RepoAgentRequest,
)
from app.modules.git_integration.ports.outbound import (
    AnalysisChange,
    AnalysisStep,
    OnboardingRunRef,
    OnboardingRunRequest,
    OnboardingRunState,
    RepoAnalysisRequest,
    RepoAnalysisResult,
)
from app.shared.authz import ActorContext


class AgentsRepoAnalyst:
    def __init__(self, agent: RepoAgentPort, *, max_steps: int = 12, max_fixes: int = 2) -> None:
        self._agent = agent
        self._max_steps = max_steps
        self._max_fixes = max_fixes

    async def analyze(self, request: RepoAnalysisRequest) -> RepoAnalysisResult:
        outcome = await self._agent.run(
            RepoAgentRequest(
                org_id=request.org_id,
                project_id=request.project_id,
                architecture_id=request.architecture_id,
                actor=request.actor,
                repository=request.repository,
                ref=request.ref,
                branch=request.branch,
                roots=request.roots,
                files=dict(request.files),
                tree=tuple(request.tree),
                prior_error=request.prior_error,
                max_steps=self._max_steps,
                max_fixes=self._max_fixes,
            )
        )
        return RepoAnalysisResult(
            status=outcome.status,
            files=dict(outcome.files) if outcome.files is not None else None,
            changes=tuple(_change(item) for item in outcome.changes),
            steps=tuple(_step(item) for item in outcome.steps),
            summary=outcome.summary,
            run_id=outcome.run_id,
            error=dict(outcome.error) if outcome.error is not None else None,
        )


def _change(item: Any) -> AnalysisChange:
    return AnalysisChange(path=item.path, status=item.status, added=item.added, removed=item.removed)


def _step(item: Any) -> AnalysisStep:
    return AnalysisStep(agent=item.agent, action=item.action, detail=item.detail, ok=item.ok)


class AgentsOnboardingRuns:
    """``OnboardingAgents`` over the agents module's ``AgentRunsPort``."""

    def __init__(self, runs: AgentRunsPort) -> None:
        self._runs = runs

    async def start(self, actor: ActorContext, request: OnboardingRunRequest) -> OnboardingRunRef:
        ref = await self._runs.start(
            actor,
            AgentRunStart(
                org_id=request.org_id,
                project_id=request.project_id,
                architecture_id=request.architecture_id,
                architecture=request.architecture,
                agent=request.agent,
                text=request.text,
                context=dict(request.context),
                idempotency_key=request.idempotency_key,
                title=request.title,
                region=request.region,
            ),
        )
        return OnboardingRunRef(session_id=ref.session_id, run_id=ref.run_id)

    async def state(self, run_id: UUID) -> OnboardingRunState | None:
        found = await self._runs.state(run_id)
        if found is None:
            return None
        return OnboardingRunState(
            status=found.status,
            proposal_id=found.proposal_id,
            report=dict(found.report),
            error=found.error,
            reply=found.reply,
        )


__all__ = ["AgentsOnboardingRuns", "AgentsRepoAnalyst"]
