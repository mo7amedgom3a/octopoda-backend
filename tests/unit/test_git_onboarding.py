"""Repository onboarding (G2): the runner's steps with in-memory fakes (no DB, no agents)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from app.core.ids import IdPrefix, encode
from app.modules.git_integration.application.actors import actor_from, actor_snapshot
from app.modules.git_integration.application.onboarding import (
    OnboardingLimits,
    OnboardingRunner,
    start_onboarding_in_process,
)
from app.modules.git_integration.domain.entities import Onboarding, Repository
from app.modules.git_integration.ports.inbound import BoundRepositorySnapshot
from app.modules.git_integration.ports.outbound import (
    OnboardingRunRef,
    OnboardingRunRequest,
    OnboardingRunState,
)
from app.shared.authz import ActorContext, Role
from app.shared.vocabulary import ActorRef, ActorType

ORG, PROJECT, ARCH = uuid4(), uuid4(), uuid4()
COMPOSE_ONLY = {
    "hasTerraform": False,
    "hasIac": True,
    "stacks": [
        {"type": "compose", "root": ".", "files": ["docker-compose.yml"], "importable": False},
        {"type": "dockerfile", "root": ".", "files": ["Dockerfile"], "importable": False},
    ],
    "app": {"languages": ["python"]},
}


class _Session:
    async def commit(self) -> None:
        return None


class _Store:
    def __init__(self, onboarding: Onboarding, repository: Repository) -> None:
        self.onboarding = onboarding
        self.repository = repository
        self.events: list[dict[str, Any]] = []

    async def get_onboarding(self, onboarding_id: UUID) -> Onboarding | None:
        return self.onboarding.model_copy(deep=True) if onboarding_id == self.onboarding.id else None

    async def get_repository(self, org_id: UUID, repository_id: UUID) -> Repository | None:
        return self.repository if repository_id == self.repository.id else None

    async def update_onboarding(self, onboarding: Onboarding) -> None:
        self.onboarding = onboarding.model_copy(deep=True)

    async def write_event(
        self, org_id: UUID, event_type: str, sync_id: UUID, architecture_id: UUID | None, payload: Any
    ) -> None:
        self.events.append({"type": event_type, **payload})


class _Snapshots:
    def __init__(self, inventory: dict[str, Any] | None) -> None:
        self.inventory = inventory

    async def snapshot(self, org_id: UUID, architecture_id: UUID) -> BoundRepositorySnapshot | None:
        if self.inventory is None:
            return None
        return BoundRepositorySnapshot(
            full_name="acme/shop",
            branch="main",
            commit_sha="a" * 40,
            root_path=".",
            provider="mock",
            files={"docker-compose.yml": "services: {}"},
            inventory=self.inventory,
        )


class _Agents:
    """Scripted runs: each agent's states are returned in turn (the last one repeats)."""

    def __init__(self, scripts: dict[str, list[OnboardingRunState]]) -> None:
        self.scripts = scripts
        self.started: list[tuple[ActorContext, OnboardingRunRequest]] = []
        self.runs: dict[UUID, str] = {}

    async def start(self, actor: ActorContext, request: OnboardingRunRequest) -> OnboardingRunRef:
        self.started.append((actor, request))
        run_id = uuid4()
        self.runs[run_id] = request.agent
        return OnboardingRunRef(session_id=uuid4(), run_id=run_id)

    async def state(self, run_id: UUID) -> OnboardingRunState | None:
        script = self.scripts[self.runs[run_id]]
        return script.pop(0) if len(script) > 1 else script[0]


def _actor() -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_1", name="Dana"),
        org_id=ORG,
        org_slug="acme",
        role=Role.ENGINEER,
        scopes=frozenset({"architectures:write"}),
        project_ids=[PROJECT],
    )


def _setup(
    inventory: dict[str, Any] | None, agents: _Agents | None
) -> tuple[OnboardingRunner, _Store, Onboarding]:
    repository = Repository(org_id=ORG, project_id=PROJECT, architecture_id=ARCH, full_name="acme/shop")
    onboarding = Onboarding(
        org_id=ORG,
        project_id=PROJECT,
        architecture_id=ARCH,
        repository_id=repository.id,
        created_by=actor_snapshot(_actor()),
        report={"architecture": "shop"},
    )
    store = _Store(onboarding, repository)

    @asynccontextmanager
    async def sessions() -> AsyncIterator[Any]:
        yield _Session()

    runner = OnboardingRunner(
        snapshots=_Snapshots(inventory),
        sync_runner=cast(Any, None),  # the design path never syncs
        store=lambda _session: cast(Any, store),
        sync=lambda _session: cast(Any, None),
        audit=lambda _session: cast(Any, None),
        agents=agents,
        sessions=sessions,
        limits=OnboardingLimits(poll_seconds=0, run_timeout_seconds=5),
    )
    return runner, store, onboarding


def test_actor_snapshot_round_trips() -> None:
    actor = _actor()
    restored = actor_from(actor_snapshot(actor), ORG)
    assert restored.actor == actor.actor
    assert restored.role is Role.ENGINEER
    assert restored.scopes == actor.scopes
    assert restored.project_ids == [PROJECT]
    assert restored.org_slug == "acme"


async def test_a_repository_without_terraform_is_designed_then_assessed() -> None:
    proposal = uuid4()
    assessment = {"proposalId": encode(IdPrefix.PROPOSAL, proposal), "review": {"verdict": "ok"}}
    agents = _Agents(
        {
            "planner": [
                OnboardingRunState(status="running"),
                OnboardingRunState(status="succeeded", proposal_id=proposal, reply="Proposed."),
            ],
            "assess": [OnboardingRunState(status="succeeded", report={"assessment": assessment})],
        }
    )
    runner, store, onboarding = _setup(COMPOSE_ONLY, agents)

    await runner.run(onboarding.id)

    done = store.onboarding
    assert done.status == "succeeded"
    assert done.path == "design"
    assert done.proposal_id == proposal
    report = done.report or {}
    assert report["assessment"] == assessment
    assert report["proposal"] == {"id": encode(IdPrefix.PROPOSAL, proposal)}
    assert report["repository"]["fullName"] == "acme/shop"
    # other IaC is reported as design input; build tooling (Dockerfile, CI) is not IaC
    assert report["otherIac"] == [
        {"type": "compose", "root": ".", "files": ["docker-compose.yml"], "usedAs": "design input"}
    ]
    assert [step["step"] for step in report["steps"]] == [
        "snapshot",
        "detect",
        "design",
        "assess",
        "report",
    ]
    assert "step" not in report
    # both runs act as the person who started the onboarding, on the onboarding's architecture
    (design_actor, design), (_, assess) = agents.started
    assert design_actor.actor.id == "usr_1" and design_actor.role is Role.ENGINEER
    assert design.agent == "planner" and design.architecture == "shop"
    assert design.context == {"onboarding": {"id": encode(IdPrefix.ONBOARDING, onboarding.id)}}
    assert assess.agent == "assess" and assess.context == {"proposalId": encode(IdPrefix.PROPOSAL, proposal)}
    assert {event["type"] for event in store.events} == {"git.onboarding.updated"}
    assert store.events[-1]["status"] == "succeeded"


async def test_a_design_waiting_on_choices_parks_and_resumes() -> None:
    proposal = uuid4()
    planner = [OnboardingRunState(status="interrupted", reply="Which tier?")]
    agents = _Agents({"planner": planner, "assess": [OnboardingRunState(status="failed")]})
    runner, store, onboarding = _setup(COMPOSE_ONLY, agents)

    await runner.run(onboarding.id)
    assert store.onboarding.status == "waiting"
    assert store.onboarding.agent_run_id is not None
    assert (store.onboarding.report or {})["design"]["reply"] == "Which tier?"
    events = len(store.events)

    await runner.run(onboarding.id)  # still unanswered: nothing happens, nothing is written
    assert store.onboarding.status == "waiting"
    assert len(store.events) == events

    planner[0] = OnboardingRunState(status="succeeded", proposal_id=proposal)  # the person answered
    await runner.run(onboarding.id)
    done = store.onboarding
    assert done.status == "succeeded"
    assert done.proposal_id == proposal
    assert [request.agent for _, request in agents.started] == ["planner", "assess"]  # no 2nd design
    # a failed assessment does not fail the onboarding: the proposal stands, the report says why
    assert "skipped" in (done.report or {})["assessment"]


async def test_a_design_without_a_proposal_fails_the_onboarding() -> None:
    agents = _Agents({"planner": [OnboardingRunState(status="failed", error={"message": "no model"})]})
    runner, store, onboarding = _setup(COMPOSE_ONLY, agents)

    await runner.run(onboarding.id)

    assert store.onboarding.status == "failed"
    assert (store.onboarding.report or {})["error"] == {"step": "design", "message": "no model"}


@pytest.mark.parametrize(
    ("inventory", "agents", "step"),
    [(None, None, "snapshot"), (COMPOSE_ONLY, None, "design")],
    ids=["unbound", "no-agents"],
)
async def test_failures_are_recorded_with_their_step(
    inventory: dict[str, Any] | None, agents: _Agents | None, step: str
) -> None:
    runner, store, onboarding = _setup(inventory, agents)

    await runner.run(onboarding.id)

    assert store.onboarding.status == "failed"
    assert (store.onboarding.report or {})["error"]["step"] == step
    await runner.run(onboarding.id)  # a finished onboarding is never run again
    assert store.onboarding.status == "failed"


async def test_one_background_task_per_onboarding() -> None:
    calls: list[UUID] = []

    class _Runner:
        async def run(self, onboarding_id: UUID) -> None:
            calls.append(onboarding_id)

    onboarding_id = uuid4()
    start_onboarding_in_process(cast(Any, _Runner()), onboarding_id)
    start_onboarding_in_process(cast(Any, _Runner()), onboarding_id)  # already running: ignored
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert calls == [onboarding_id]
