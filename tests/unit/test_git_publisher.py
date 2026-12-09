"""Posting the PR comment: one comment per PR, content-hash idempotent, failures are notes."""

from __future__ import annotations

import uuid

from redis.exceptions import RedisError

from app.modules.git_integration.adapters.rate_limit import RedisWebhookLimiter
from app.modules.git_integration.application.publisher import GitHubPrPublisher, NoopPublisher
from app.modules.git_integration.application.rate_limit import MemoryWebhookLimiter
from app.modules.git_integration.domain.entities import PrComment, PullRequest, Repository
from app.modules.git_integration.domain.value_objects import GitProvider
from app.modules.git_integration.infrastructure.github.client import GitHubError
from app.modules.git_integration.ports.outbound import CommentRef, PullRequestRef


class FakeStore:
    def __init__(self) -> None:
        self.rows: dict[tuple[uuid.UUID, int], PrComment] = {}
        self.pull_requests: list[PullRequest] = []

    async def comment_for(self, repository_id: uuid.UUID, pr_number: int) -> PrComment | None:
        return self.rows.get((repository_id, pr_number))

    async def insert_comment(self, comment: PrComment) -> None:
        self.rows[(comment.repository_id, comment.pr_number)] = comment

    async def update_comment(self, comment: PrComment) -> None:
        self.rows[(comment.repository_id, comment.pr_number)] = comment

    async def find_pull_request(
        self, org_id: uuid.UUID, repository_id: uuid.UUID, number: int
    ) -> PullRequest | None:
        return next(
            (
                item
                for item in self.pull_requests
                if item.repository_id == repository_id and item.number == number
            ),
            None,
        )

    async def insert_pull_request(self, pull_request: PullRequest) -> None:
        self.pull_requests.append(pull_request)

    async def update_pull_request(self, pull_request: PullRequest) -> None:
        return None


class FakeWriter:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.pulls: list[dict[str, object]] = []
        self.fail = fail

    async def create_comment(
        self, *, installation: str, full_name: str, number: int, body: str
    ) -> CommentRef:
        self.calls.append(("create", body))
        if self.fail:
            raise GitHubError("boom")
        return CommentRef(id="1001", url="https://github.test/c/1001")

    async def update_comment(
        self, *, installation: str, full_name: str, comment_id: str, body: str
    ) -> CommentRef:
        self.calls.append(("update", body))
        if self.fail:
            raise GitHubError("boom")
        return CommentRef(id=comment_id, url="https://github.test/c/1001")

    async def commit_files(self, **kwargs: object) -> str:
        if self.fail:
            raise GitHubError("boom")
        self.calls.append(("commit", str(kwargs["branch"])))
        return "abc123"

    async def open_pull_request(self, **kwargs: object) -> PullRequestRef:
        if self.fail:
            raise GitHubError("boom")
        self.pulls.append(kwargs)
        return PullRequestRef(number=41, url="https://github.test/pull/41", head_sha="abc123")


def repository(**overrides: object) -> Repository:
    base = {
        "org_id": uuid.uuid4(),
        "project_id": uuid.uuid4(),
        "architecture_id": uuid.uuid4(),
        "provider": GitProvider.GITHUB,
        "full_name": "acme/orders-infra",
        "installation_ref": "5001",
    }
    return Repository(**{**base, **overrides})  # type: ignore[arg-type]


async def test_the_first_report_creates_one_comment() -> None:
    store, writer = FakeStore(), FakeWriter()
    result = await GitHubPrPublisher(store, writer).comment(
        repository=repository(), pr_number=41, markdown="# report", ci_sync_id=uuid.uuid4()
    )
    assert (result.posted, result.updated, result.url) == (True, False, "https://github.test/c/1001")
    assert writer.calls == [("create", "# report")]
    assert len(store.rows) == 1


async def test_the_same_report_makes_no_github_call() -> None:
    store, writer = FakeStore(), FakeWriter()
    publisher = GitHubPrPublisher(store, writer)
    sync_id = uuid.uuid4()
    target = repository()
    await publisher.comment(repository=target, pr_number=41, markdown="# report", ci_sync_id=sync_id)
    again = await publisher.comment(repository=target, pr_number=41, markdown="# report", ci_sync_id=sync_id)
    assert again.skipped is True
    assert len(writer.calls) == 1


async def test_a_changed_report_updates_the_same_comment() -> None:
    store, writer = FakeStore(), FakeWriter()
    publisher = GitHubPrPublisher(store, writer)
    target = repository()
    await publisher.comment(repository=target, pr_number=41, markdown="# v1", ci_sync_id=uuid.uuid4())
    result = await publisher.comment(
        repository=target, pr_number=41, markdown="# v2", ci_sync_id=uuid.uuid4()
    )
    assert result.updated is True and result.posted is False
    assert writer.calls == [("create", "# v1"), ("update", "# v2")]
    assert store.rows[(target.id, 41)].markdown_hash != ""


async def test_a_failure_is_a_reason_not_an_exception() -> None:
    store, writer = FakeStore(), FakeWriter(fail=True)
    result = await GitHubPrPublisher(store, writer).comment(
        repository=repository(), pr_number=41, markdown="# report", ci_sync_id=uuid.uuid4()
    )
    assert result.posted is False
    assert result.reason and "GitHubError" in result.reason
    assert store.rows == {}


async def test_a_non_github_binding_is_skipped() -> None:
    store, writer = FakeStore(), FakeWriter()
    result = await GitHubPrPublisher(store, writer).comment(
        repository=repository(provider=GitProvider.MOCK, installation_ref=None),
        pr_number=41,
        markdown="# report",
        ci_sync_id=uuid.uuid4(),
    )
    assert result.skipped is True
    assert writer.calls == []


async def test_the_noop_publisher_never_calls_github() -> None:
    result = await NoopPublisher().comment(
        repository=repository(), pr_number=41, markdown="# report", ci_sync_id=uuid.uuid4()
    )
    assert result.skipped is True


# --- limiters ------------------------------------------------------------------------------------


async def test_the_memory_limiter_opens_a_window_per_key() -> None:
    limiter = MemoryWebhookLimiter()
    assert await limiter.retry_after("5001", 2) is None
    assert await limiter.retry_after("5001", 2) is None
    retry = await limiter.retry_after("5001", 2)
    assert retry is not None and 1 <= retry <= 60
    assert await limiter.retry_after("6002", 2) is None


class BrokenRedis:
    def pipeline(self) -> BrokenRedis:
        return self

    def incr(self, key: str) -> None:
        return None

    def expire(self, key: str, ttl: int) -> None:
        return None

    async def execute(self) -> tuple[int, bool]:
        raise RedisError("down")


async def test_the_redis_limiter_falls_back_when_redis_is_down() -> None:
    limiter = RedisWebhookLimiter(BrokenRedis(), MemoryWebhookLimiter())  # type: ignore[arg-type]
    assert await limiter.retry_after("5001", 1) is None
    assert await limiter.retry_after("5001", 1) is not None


class CountingRedis:
    def __init__(self, count: int) -> None:
        self.count = count

    def pipeline(self) -> CountingRedis:
        return self

    def incr(self, key: str) -> None:
        return None

    def expire(self, key: str, ttl: int) -> None:
        return None

    async def execute(self) -> tuple[int, bool]:
        return (self.count, True)


async def test_the_redis_limiter_shares_one_bucket() -> None:
    limiter = RedisWebhookLimiter(CountingRedis(3), MemoryWebhookLimiter())  # type: ignore[arg-type]
    retry = await limiter.retry_after("5001", 2)
    assert retry is not None and 1 <= retry <= 60


# --- fix pull requests ---------------------------------------------------------------------------


async def test_a_fix_opens_one_pull_request_and_tracks_it() -> None:
    store, writer = FakeStore(), FakeWriter()
    result = await GitHubPrPublisher(store, writer).open_fix_pr(
        repository=repository(),
        ci_sync_id=uuid.uuid4(),
        base_sha="a" * 40,
        branch="octopoda/repo-fix-abc",
        files={"main.tf": "fixed"},
        title="Fix",
        body="Body",
    )
    assert (result.opened, result.number, result.branch) == (
        True,
        41,
        "octopoda/repo-fix-abc",
    )
    assert [name for name, _ in writer.calls] == ["commit"]
    assert writer.pulls and writer.pulls[0]["base"] == "main"
    assert len(store.pull_requests) == 1
    assert store.pull_requests[0].number == 41
    assert store.pull_requests[0].state.value == "open"


async def test_a_failing_github_write_is_a_reason_not_an_exception() -> None:
    store, writer = FakeStore(), FakeWriter(fail=True)
    result = await GitHubPrPublisher(store, writer).open_fix_pr(
        repository=repository(),
        ci_sync_id=uuid.uuid4(),
        base_sha="a" * 40,
        branch="octopoda/repo-fix-abc",
        files={"main.tf": "fixed"},
        title="Fix",
        body="Body",
    )
    assert result.opened is False
    assert result.reason and "GitHubError" in result.reason
    assert store.pull_requests == []


async def test_no_files_means_no_pull_request() -> None:
    result = await GitHubPrPublisher(FakeStore(), FakeWriter()).open_fix_pr(
        repository=repository(),
        ci_sync_id=uuid.uuid4(),
        base_sha="a" * 40,
        branch="octopoda/repo-fix-abc",
        files={},
        title="Fix",
        body="Body",
    )
    assert result.skipped is True


async def test_the_noop_publisher_does_not_open_a_pull_request() -> None:
    result = await NoopPublisher().open_fix_pr(
        repository=repository(),
        ci_sync_id=uuid.uuid4(),
        base_sha="a" * 40,
        branch="b",
        files={"main.tf": "x"},
        title="Fix",
        body="Body",
    )
    assert result.skipped is True
