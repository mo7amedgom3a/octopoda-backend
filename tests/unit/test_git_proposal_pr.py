"""Opening a pull request for a proposal (the outbound half of the Git loop)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.modules.git_integration.application.policy import InvalidGitRequestError
from app.modules.git_integration.application.services import ArchitectureRef, GitService
from app.modules.git_integration.domain.entities import PullRequest, Repository
from app.modules.git_integration.domain.value_objects import GitProvider, PullRequestState
from app.modules.git_integration.ports.outbound import FixPullRequestResult
from app.shared.authz import ActorContext
from app.shared.vocabulary import ActorRef, ActorType


class FakeStore:
    def __init__(self, repository: Repository | None) -> None:
        self.repository = repository
        self.pull_requests: list[PullRequest] = []

    async def binding_for_architecture(self, org_id: Any, architecture_id: Any) -> Any:
        return self.repository

    async def list_pull_requests(self, org_id: Any, repository_id: Any) -> list[PullRequest]:
        return list(self.pull_requests)


class FakeRenderer:
    def __init__(self, files: dict[str, str] | None) -> None:
        self.files = files
        self.calls: list[dict[str, Any]] = []

    async def render(self, *, org_id: Any, architecture_id: Any, proposal_id: Any) -> Any:
        self.calls.append({"proposal_id": proposal_id})
        return self.files


class FakePublisher:
    def __init__(self, store: FakeStore, *, fail: str | None = None) -> None:
        self._store = store
        self._fail = fail
        self.calls: list[dict[str, Any]] = []

    async def open_change_pr(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._fail:
            return FixPullRequestResult(reason=self._fail)
        pull = PullRequest(
            org_id=kwargs["repository"].org_id,
            repository_id=kwargs["repository"].id,
            proposal_id=kwargs["proposal_id"],
            version_id=kwargs["version_id"],
            number=7,
            url="https://github.test/pull/7",
            branch=kwargs["branch"],
            base_branch=kwargs["repository"].default_branch,
            state=PullRequestState.OPEN,
            head_sha="a" * 40,
        )
        self._store.pull_requests.append(pull)
        return FixPullRequestResult(opened=True, number=7, url=pull.url, branch=kwargs["branch"])


class FakeAudit:
    def __init__(self) -> None:
        self.entries: list[Any] = []

    async def record(self, entry: Any) -> None:
        self.entries.append(entry)


class FakeSync:
    async def start(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def finish(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def finish_by_key(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def record(self, *args: Any, **kwargs: Any) -> None:
        return None


def repository(**overrides: Any) -> Repository:
    base = {
        "org_id": uuid4(),
        "project_id": uuid4(),
        "architecture_id": uuid4(),
        "provider": GitProvider.GITHUB,
        "full_name": "mo7amedgom3a/octopoda-demo-infra",
        "root_path": "terraform",
        "default_branch": "main",
        "installation_ref": "189182476",
    }
    return Repository(**{**base, **overrides})


def service(
    repository_row: Repository | None, renderer: FakeRenderer, publisher: FakePublisher | None
) -> tuple[GitService, FakeStore, FakeAudit]:
    store = FakeStore(repository_row)
    audit = FakeAudit()
    bound = publisher or FakePublisher(store)
    return (
        GitService(  # type: ignore[arg-type]
            object(),
            store,
            sources={},
            runner=object(),  # type: ignore[arg-type]
            audit=audit,  # type: ignore[arg-type]
            sync=FakeSync(),  # type: ignore[arg-type]
            renderer=renderer,
            publisher=bound,
        ),
        store,
        audit,
    )


def actor() -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_1"),
        org_id=uuid4(),
        org_slug="acme",
        role=None,
        scopes=frozenset({"arch:write"}),
    )


def scope(repository_row: Repository) -> ArchitectureRef:
    return ArchitectureRef(
        org_id=repository_row.org_id,
        project_id=repository_row.project_id,
        architecture_id=repository_row.architecture_id or uuid4(),
        slug="orders",
    )


async def test_a_proposal_becomes_a_pull_request_under_the_bound_root() -> None:
    bound = repository()
    renderer = FakeRenderer({"main.tf": "x", "modules/net/vpc.tf": "y"})
    subject, _store, audit = service(bound, renderer, None)
    proposal_id = uuid4()

    pull = await subject.open_proposal_pull_request(
        actor(), scope(bound), proposal_id=proposal_id, title="Add a queue", rationale="because"
    )

    assert pull.number == 7 and pull.state is PullRequestState.OPEN
    publisher = subject._publisher
    assert publisher.calls[0]["files"] == {
        "terraform/main.tf": "x",
        "terraform/modules/net/vpc.tf": "y",
    }
    assert publisher.calls[0]["branch"].startswith("octopoda/proposal-")
    assert "octopoda:proposal" in publisher.calls[0]["body"]
    assert pull.proposal_id == proposal_id
    assert [entry.action.value for entry in audit.entries] == ["git.pull_request_opened"]


async def test_a_second_click_returns_the_open_pull_request() -> None:
    bound = repository()
    renderer = FakeRenderer({"main.tf": "x"})
    subject, _store, _audit = service(bound, renderer, None)
    proposal_id = uuid4()
    first = await subject.open_proposal_pull_request(actor(), scope(bound), proposal_id=proposal_id)
    publisher = subject._publisher
    calls_before = len(publisher.calls)

    again = await subject.open_proposal_pull_request(actor(), scope(bound), proposal_id=proposal_id)

    assert again.number == first.number
    assert len(publisher.calls) == calls_before  # no second commit / PR


async def test_a_proposal_that_no_longer_applies_is_a_conflict() -> None:
    bound = repository()
    subject, _store, _audit = service(bound, FakeRenderer(None), None)
    with pytest.raises(ConflictError):
        await subject.open_proposal_pull_request(actor(), scope(bound), proposal_id=uuid4())


async def test_a_mock_binding_cannot_open_a_pull_request() -> None:
    bound = repository(provider=GitProvider.MOCK, installation_ref=None)
    subject, _store, _audit = service(bound, FakeRenderer({"main.tf": "x"}), None)
    with pytest.raises(InvalidGitRequestError):
        await subject.open_proposal_pull_request(actor(), scope(bound), proposal_id=uuid4())


async def test_an_unbound_architecture_is_a_404() -> None:
    subject, _store, _audit = service(None, FakeRenderer({"main.tf": "x"}), None)
    with pytest.raises(NotFoundError):
        await subject.open_proposal_pull_request(
            actor(),
            ArchitectureRef(org_id=uuid4(), project_id=uuid4(), architecture_id=uuid4(), slug="x"),
            proposal_id=uuid4(),
        )


async def test_a_github_failure_is_reported_not_swallowed() -> None:
    bound = repository()
    store = FakeStore(bound)
    failing = FakePublisher(store, fail="GitHubError: forbidden")
    subject, _store, _audit = service(bound, FakeRenderer({"main.tf": "x"}), failing)
    with pytest.raises(OctopodaError, match="forbidden"):
        await subject.open_proposal_pull_request(actor(), scope(bound), proposal_id=uuid4())
