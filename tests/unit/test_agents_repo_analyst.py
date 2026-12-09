"""The A9 repository analyst: the plan/fix loop, its bounds, and the no-model fallback."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.modules.agents.application.repo_agent import RepoAnalyst
from app.modules.agents.ports.inbound import RepoAgentRequest
from app.modules.agents.ports.outbound import RepoCommandOutcome, RepoWorkspaceRequest
from app.shared.vocabulary import ActorRef, ActorType

MAIN_TF = 'resource "aws_s3_bucket" "b" { bucket = "x" }\n'
BROKEN = 'resource "aws_s3_bucket" "b" { bucket = }\n'


class FakeThinker:
    """A scripted model: returns the next JSON action, one per call."""

    def __init__(self, owner: FakeThinkers) -> None:
        self._owner = owner

    def available(self) -> bool:
        return self._owner.configured

    async def structured(self, schema: Any, *, node: str, system: str, user: str) -> Any:
        index = self._owner.calls
        self._owner.calls += 1
        raw = (
            self._owner.actions[index]
            if index < len(self._owner.actions)
            else '{"action": "finish", "summary": "done"}'
        )
        return schema.model_validate_json(raw)


class FakeThinkers:
    def __init__(self, actions: list[str], *, configured: bool = True) -> None:
        self.actions = actions
        self.configured = configured
        self.calls = 0

    def for_run(self, *, budget_tokens: int) -> FakeThinker:
        return FakeThinker(self)


class FakeWorkspace:
    def __init__(self, request: RepoWorkspaceRequest) -> None:
        self.request = request
        self.files = dict(request.files)
        self.commands: list[tuple[str, ...]] = []
        self.closed = False
        #: plan fails until a write happens (the "fix" story)
        self.plan_ok = True

    async def run(self, argv: Any, *, cwd: str = "", timeout_seconds: int = 180) -> RepoCommandOutcome:
        argv = tuple(argv)
        self.commands.append(argv)
        handlers = {
            "ls": lambda: RepoCommandOutcome(0, "\n".join(sorted(self.files)), ""),
            "rg": lambda: RepoCommandOutcome(
                0,
                "\n".join(line for line in "".join(self.files.values()).splitlines() if argv[-2] in line),
                "",
            ),
            "tofu": self._tofu,
        }
        handler = handlers.get(argv[0])
        return handler() if handler is not None else RepoCommandOutcome(2, "", "unsupported")

    def _tofu(self) -> RepoCommandOutcome:
        argv = self.commands[-1]
        if argv[1] == "plan":
            if self.plan_ok:
                return RepoCommandOutcome(0, "Plan: 1 to add", "")
            return RepoCommandOutcome(1, "", "Error: Invalid expression")
        return RepoCommandOutcome(0, "initialized" if argv[1] == "init" else "", "")

    async def write(self, files: dict[str, str]) -> None:
        self.files.update(files)

    async def read(self, paths: Any) -> dict[str, str]:
        return {path: self.files[path] for path in paths if path in self.files}

    async def close(self) -> None:
        self.closed = True


class FakeWorkspaces:
    def __init__(self) -> None:
        self.opened: list[FakeWorkspace] = []

    async def open(self, request: RepoWorkspaceRequest) -> FakeWorkspace:
        workspace = FakeWorkspace(request)
        self.opened.append(workspace)
        return workspace


def request(*, root: str = ".") -> RepoAgentRequest:
    return RepoAgentRequest(
        org_id=uuid4(),
        project_id=uuid4(),
        architecture_id=uuid4(),
        actor=ActorRef(type=ActorType.USER, id="usr_1"),
        repository="acme/orders-infra",
        ref="a" * 40,
        branch="main",
        roots=(root,),
        files={"main.tf": MAIN_TF, "README.md": "# orders\n"},
        tree=("main.tf", "README.md"),
        max_steps=6,
    )


async def test_a_repository_that_already_plans_is_clean_and_untouched() -> None:
    router = FakeThinkers(['{"action": "ls", "path": "."}', '{"action": "finish", "summary": "ok"}'])
    workspaces = FakeWorkspaces()
    outcome = await RepoAnalyst(thinkers=router, workspaces=workspaces).run(request())
    assert outcome.status == "clean"
    assert outcome.files is None
    assert workspaces.opened[0].commands[-1] == (
        "tofu",
        "plan",
        "-refresh=false",
        "-lock=false",
        "-input=false",
        "-no-color",
        "-out=tfplan",
    )
    assert workspaces.opened[0].closed is True


async def test_a_failing_plan_is_handed_to_the_fixer_which_corrects_it() -> None:
    router = FakeThinkers(
        [
            '{"action": "read", "paths": ["main.tf"]}',
            '{"action": "tofu", "args": ["plan"]}',
            '{"action": "write", "write": {"main.tf": "fixed"}}',
            '{"action": "tofu", "args": ["plan"]}',
        ]
    )
    target = request()
    workspace = FakeWorkspace(
        RepoWorkspaceRequest(
            org_id=target.org_id,
            project_id=target.project_id,
            architecture_id=target.architecture_id,
            run_id=uuid4(),
            files=dict(target.files),
        )
    )
    workspace.plan_ok = False  # the analyst's plan fails ...
    original_write = workspace.write

    async def write_and_fix(files: dict[str, str]) -> None:
        await original_write(files)
        workspace.plan_ok = True  # ... and only after the fixer writes does it pass

    workspace.write = write_and_fix  # type: ignore[method-assign]

    class _Workspaces:
        async def open(self, item: RepoWorkspaceRequest) -> FakeWorkspace:
            return workspace

    outcome = await RepoAnalyst(thinkers=router, workspaces=_Workspaces()).run(target)
    assert outcome.status == "fixed"
    assert outcome.files == {**target.files, "main.tf": "fixed"}
    assert outcome.changes and outcome.changes[0].path == "main.tf"
    assert any(step.agent == "fixer" for step in outcome.steps)
    assert any(step.agent == "analyst" for step in outcome.steps)


async def test_without_a_model_it_only_proves_the_plan() -> None:
    router = FakeThinkers([], configured=False)
    workspaces = FakeWorkspaces()
    outcome = await RepoAnalyst(thinkers=router, workspaces=workspaces).run(request())
    assert outcome.status == "clean"
    assert outcome.files is None
    assert outcome.summary and "No model" in outcome.summary
    assert workspaces.opened[0].commands[:2] == [
        ("tofu", "init", "-backend=false", "-input=false", "-no-color"),
        ("tofu", "plan", "-refresh=false", "-lock=false", "-input=false", "-no-color", "-out=tfplan"),
    ]


async def test_a_plan_failure_without_a_model_is_reported_not_hidden() -> None:
    router = FakeThinkers([], configured=False)
    workspace = FakeWorkspace(
        RepoWorkspaceRequest(
            org_id=uuid4(), project_id=uuid4(), architecture_id=uuid4(), run_id=uuid4(), files={}
        )
    )
    workspace.plan_ok = False

    class _Workspaces:
        async def open(self, item: RepoWorkspaceRequest) -> FakeWorkspace:
            return workspace

    outcome = await RepoAnalyst(thinkers=router, workspaces=_Workspaces()).run(request())
    assert outcome.status == "failed"
    assert outcome.error and "Invalid expression" in outcome.error["message"]
    assert workspace.closed is True
