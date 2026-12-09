"""Two-way sync, platform → git: path guard, sync state, the export runner, the webhook settle."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.git_integration.application.export import (
    DRY_RUN,
    FAILED,
    PUSHED,
    SKIPPED,
    UNCHANGED,
    ExportPathError,
    GitExportRunner,
    managed_files,
)
from app.modules.git_integration.application.runner import (
    AutoApplyGuardrails,
    _guardrail_reason,
    split_managed,
)
from app.modules.git_integration.application.sync_state import (
    DIVERGED,
    GIT_AHEAD,
    IN_SYNC,
    PLATFORM_AHEAD,
    UNLINKED,
    derive_state,
)
from app.modules.git_integration.application.webhooks import is_sync_branch
from app.modules.git_integration.domain.entities import PullRequest, Repository, SyncLink
from app.modules.git_integration.domain.report import render_comment
from app.modules.git_integration.domain.value_objects import GitProvider, PullRequestState
from app.modules.git_integration.ports.outbound import (
    HeadVersion,
    PullRequestRef,
    RenderedExport,
    ScanResult,
)
from app.modules.terraform.application.exporter import owned_by_folder
from app.modules.terraform.ports.outbound import RevisionDocument, VersionSnapshot
from app.shared.audit import AuditEntry
from app.shared.clock import utcnow
from app.shared.vocabulary import ActorRef

ORG, PROJECT, ARCH = uuid4(), uuid4(), uuid4()
V1, V2 = uuid4(), uuid4()
COMPONENT = uuid4()
PLAN = {"format_version": "1.2", "resource_changes": []}


def binding(**overrides: Any) -> Repository:
    values: dict[str, Any] = {
        "org_id": ORG,
        "project_id": PROJECT,
        "architecture_id": ARCH,
        "provider": GitProvider.GITHUB,
        "full_name": "acme/infra",
        "installation_ref": "42",
        "default_branch": "main",
    }
    values.update(overrides)
    return Repository(**values)


def head(
    version: UUID = V2, *, seq: int = 2, age: int = 120, source_commit: str | None = None
) -> HeadVersion:
    return HeadVersion(
        id=version, seq=seq, created_at=utcnow() - timedelta(seconds=age), source_commit=source_commit
    )


# --- the managed-folder guard ------------------------------------------------------------------


def test_managed_files_prefix_every_path() -> None:
    assert managed_files("infra/octopoda", {"main.tf": "a", "modules/net/main.tf": "b"}) == {
        "infra/octopoda/main.tf": "a",
        "infra/octopoda/modules/net/main.tf": "b",
    }


@pytest.mark.parametrize(
    ("root", "path"),
    [
        ("octopoda", "../main.tf"),
        ("octopoda", "modules/../../x.tf"),
        ("octopoda", "/etc/passwd"),
        ("octopoda", "a\\b.tf"),
        ("", "main.tf"),
        ("../up", "main.tf"),
        ("a/../..", "main.tf"),
        ("a/./b", "main.tf"),
    ],
)
def test_managed_files_never_escape_the_folder(root: str, path: str) -> None:
    with pytest.raises(ExportPathError):
        managed_files(root, {path: "x"})


def test_managed_root_defaults_under_the_terraform_root() -> None:
    assert binding().managed_root == "octopoda"
    assert binding(root_path="infra").managed_root == "infra/octopoda"
    assert binding(managed_path="/platform/").managed_root == "platform"
    assert binding().rolling_branch == f"octopoda/sync/{str(ARCH).replace('-', '')[:8]}"


def test_the_managed_folder_is_always_watched() -> None:
    scoped = binding(root_paths=("services/api",), managed_path="platform")
    assert scoped.watches_paths(["platform/main.tf"])
    assert not scoped.watches_paths(["docs/readme.md"])


# --- sync state ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cursor", "version", "branch_sha", "conflict", "expected"),
    [
        ({}, head(), "aaa", False, UNLINKED),
        ({"last_exported_version_id": V2, "last_imported_sha": "aaa"}, head(), "aaa", False, IN_SYNC),
        ({"last_exported_version_id": V1, "last_imported_sha": "aaa"}, head(), "aaa", False, PLATFORM_AHEAD),
        ({"last_exported_version_id": V2, "last_imported_sha": "aaa"}, head(), "bbb", False, GIT_AHEAD),
        ({"last_exported_version_id": V1, "last_imported_sha": "aaa"}, head(), "bbb", False, DIVERGED),
        ({"last_exported_version_id": V2, "last_imported_sha": "aaa"}, head(), "aaa", True, DIVERGED),
        # A version that came from git is not "platform ahead" (nothing to push back).
        (
            {"last_exported_version_id": V1, "last_imported_sha": "ccc"},
            head(source_commit="ccc"),
            "ccc",
            False,
            IN_SYNC,
        ),
        # The branch could not be read: git is not called ahead.
        ({"last_exported_version_id": V2, "last_imported_sha": "aaa"}, head(), None, False, IN_SYNC),
        # The branch is at what we last exported (our PR merged by fast-forward).
        ({"last_exported_version_id": V2, "last_exported_sha": "ddd"}, head(), "ddd", False, IN_SYNC),
    ],
)
def test_derive_state(
    cursor: dict[str, Any], version: HeadVersion, branch_sha: str | None, conflict: bool, expected: str
) -> None:
    assert derive_state(binding(**cursor), version, branch_sha, conflict=conflict).state == expected


# --- the hand-written root and the managed folder are separate plans --------------------------------


def test_split_managed_separates_the_two_roots() -> None:
    effective = {"main.tf": "h", "octopoda/main.tf": "m", "octopoda/modules/net/main.tf": "n"}
    repo_files = {
        "main.tf": "h",
        "octopoda/main.tf": "m",
        "octopoda/modules/net/main.tf": "n",
        "README.md": "r",
    }
    hand, managed = split_managed(effective, repo_files, ".", "octopoda")
    assert hand == {"main.tf": "h"}
    assert managed == {"main.tf": "m", "modules/net/main.tf": "n"}

    nested = {"infra/main.tf": "h", "infra/octopoda/main.tf": "m"}
    hand, managed = split_managed(
        {"main.tf": "h", "octopoda/main.tf": "m"}, nested, "infra", "infra/octopoda"
    )
    assert hand == {"main.tf": "h"}
    assert managed == {"main.tf": "m"}


@pytest.mark.parametrize(
    ("branch", "expected"),
    [
        ("octopoda/sync/abcd1234", True),
        ("octopoda/sync/abcd1234-v7", True),
        ("octopoda/sync/abcd1234-vx", False),
        ("feature/x", False),
        (None, False),
    ],
)
def test_is_sync_branch(branch: str | None, expected: bool) -> None:
    assert is_sync_branch(binding(sync_branch="octopoda/sync/abcd1234"), branch) is expected
    assert is_sync_branch(binding(sync_branch="octopoda/sync/abcd1234-v3"), branch) is expected


# --- the export runner with fakes -----------------------------------------------------------------


class FakeSession:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class FakeStore:
    def __init__(self, repository: Repository, *, locked: bool = False) -> None:
        self.repository = repository
        self.locked = locked
        self.links: list[SyncLink] = []
        self.pulls: dict[int, PullRequest] = {}
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def lock_repository(self, repository_id: UUID) -> bool:
        return not self.locked

    async def get_repository(self, org_id: UUID, repository_id: UUID) -> Repository | None:
        return self.repository.model_copy(deep=True)

    async def update_repository(self, repository: Repository) -> None:
        self.repository = repository

    async def export_candidates(self, *, limit: int = 50) -> list[Repository]:
        return [self.repository]

    async def pull_request_for_branch(self, repository_id: UUID, branch: str) -> PullRequest | None:
        found = [pull for pull in self.pulls.values() if pull.branch == branch]
        return found[-1] if found else None

    async def find_pull_request(self, org_id: UUID, repository_id: UUID, number: int) -> PullRequest | None:
        return self.pulls.get(number)

    async def insert_pull_request(self, pull_request: PullRequest) -> None:
        assert pull_request.number is not None
        self.pulls[pull_request.number] = pull_request

    async def update_pull_request(self, pull_request: PullRequest) -> None:
        assert pull_request.number is not None
        self.pulls[pull_request.number] = pull_request

    async def insert_link(self, link: SyncLink) -> bool:
        self.links.append(link)
        return True

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        sync_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None:
        self.events.append((event_type, payload))


class FakeAudit:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class FakeVersions:
    def __init__(self, version: HeadVersion | None) -> None:
        self.version = version

    async def latest(self, org_id: UUID, architecture_id: UUID) -> HeadVersion | None:
        return self.version

    async def link_commit(self, org_id: UUID, architecture_id: UUID, version_id: UUID, sha: str) -> bool:
        return True

    async def revision_of(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None:
        return 1


class FakeExporter:
    def __init__(
        self, files: dict[str, str] | None = None, *, previous: dict[str, str] | None = None
    ) -> None:
        self.files = (
            files if files is not None else {"main.tf": 'module "data" {}\n', "modules/data/main.tf": "x"}
        )
        #: how any version but the head (V2) renders: by default, differently
        self.previous = previous if previous is not None else {"main.tf": "# an older render\n"}
        self.baselines: list[dict[str, Any] | None] = []

    async def render_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, managed_root: str
    ) -> RenderedExport | None:
        files = self.files if version_id == V2 else self.previous
        if not files:
            return None
        return RenderedExport(
            version_id=version_id,
            seq=2,
            files=dict(files),
            addresses={"module.data.aws_s3_bucket.logs": COMPONENT},
        )

    async def baseline(
        self, plan_document: dict[str, Any] | None, addresses: dict[str, UUID], files: dict[str, str]
    ) -> dict[str, Any]:
        self.baselines.append(plan_document)
        return {
            "components": {k: str(v) for k, v in addresses.items()},
            "values": {} if plan_document else None,
        }


class FakeScanner:
    def __init__(self, *, plan: dict[str, Any] | None = PLAN, error: dict[str, Any] | None = None) -> None:
        self.plan = plan
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def scan(self, **kwargs: Any) -> ScanResult:
        self.calls.append(kwargs)
        return ScanResult(
            run_id=uuid4(),
            status="succeeded",
            summary={"high": 1, "total": 1},
            plan=self.plan,
            plan_error=self.error,
            plan_summary={"add": 1, "change": 0, "destroy": 0},
            top_findings=({"severity": "high", "ruleId": "CKV_AWS_1", "title": "Bucket | logging"},),
        )


class FakeGitHub:
    def __init__(self, branches: dict[str, str] | None = None, *, unchanged: bool = False) -> None:
        self.branches = dict(branches or {"main": "main-sha"})
        self.unchanged = unchanged
        self.commits: list[dict[str, Any]] = []
        self.prs: list[dict[str, Any]] = []

    async def head_sha(self, *, installation: str, full_name: str, branch: str) -> str | None:
        return self.branches.get(branch)

    async def commit_files(self, **kwargs: Any) -> str:
        self.commits.append(kwargs)
        if self.unchanged:
            return str(kwargs["base_sha"])
        sha = f"commit-{len(self.commits)}"
        self.branches[kwargs["branch"]] = sha
        return sha

    async def open_pull_request(self, **kwargs: Any) -> PullRequestRef:
        self.prs.append(kwargs)
        return PullRequestRef(number=7, url="https://github.com/acme/infra/pull/7")

    async def create_comment(self, **kwargs: Any) -> Any:  # pragma: no cover - unused
        raise NotImplementedError

    async def update_comment(self, **kwargs: Any) -> Any:  # pragma: no cover - unused
        raise NotImplementedError


def make_runner(
    store: FakeStore,
    *,
    version: HeadVersion | None = None,
    exporter: FakeExporter | None = None,
    scanner: FakeScanner | None = None,
    github: FakeGitHub | None = None,
    audit: FakeAudit | None = None,
) -> GitExportRunner:
    @asynccontextmanager
    async def sessions() -> AsyncIterator[Any]:
        yield FakeSession()

    exporter = exporter or FakeExporter()
    versions = FakeVersions(version if version is not None else head())
    audit = audit or FakeAudit()
    return GitExportRunner(
        exporter=lambda _session: exporter,
        versions=lambda _session: versions,
        scanner=scanner or FakeScanner(),
        store=lambda _session: store,  # type: ignore[arg-type,return-value]
        audit=lambda _session: audit,
        github=github,
        sessions=sessions,
        quiet_seconds=30,
    )


async def test_first_export_commits_the_managed_folder_and_opens_the_sync_pr() -> None:
    store, github, scanner, audit = (
        FakeStore(binding(last_exported_version_id=V1)),
        FakeGitHub(),
        FakeScanner(),
        FakeAudit(),
    )
    outcome = await make_runner(store, github=github, scanner=scanner, audit=audit).export(
        ORG, store.repository.id
    )

    assert outcome.status == PUSHED, outcome
    commit = github.commits[0]
    assert commit["base_sha"] == "main-sha"
    assert commit["branch"] == store.repository.rolling_branch
    assert commit["replace_prefix"] == "octopoda"
    assert set(commit["files"]) == {"octopoda/main.tf", "octopoda/modules/data/main.tf", "octopoda/README.md"}
    # planned as its own root, before anything was pushed
    assert scanner.calls[0]["trigger"] == "git-export"
    assert "README.md" not in scanner.calls[0]["files"]
    pr = github.prs[0]
    assert pr["base"] == "main" and pr["head"] == commit["branch"]
    assert "CKV_AWS_1" in pr["body"] and "Bucket / logging" in pr["body"]
    assert "**Findings:** 1 high." in pr["body"]
    saved = store.repository
    assert saved.last_exported_version_id == V2 and saved.last_exported_sha == "commit-1"
    # the PR's baseline waits for the merge; the merge base is untouched
    assert saved.pending_baseline is not None and saved.pending_baseline["seq"] == 2
    assert saved.export_baseline is None
    assert [link.direction for link in store.links] == ["out"]
    assert store.pulls[7].state is PullRequestState.OPEN and store.pulls[7].version_id == V2
    assert store.events[0][0] == "git.export.completed"
    assert audit.entries[0].action.value == "git.exported"


async def test_an_open_sync_pr_is_fast_forwarded() -> None:
    repo = binding(last_exported_version_id=V1, sync_branch="octopoda/sync/abc")
    store = FakeStore(repo)
    store.pulls[7] = PullRequest(
        org_id=ORG, repository_id=repo.id, number=7, branch="octopoda/sync/abc", state=PullRequestState.OPEN
    )
    github = FakeGitHub({"main": "main-sha", "octopoda/sync/abc": "branch-sha"})
    outcome = await make_runner(store, github=github).export(ORG, repo.id)
    assert outcome.status == PUSHED
    assert github.commits[0]["base_sha"] == "branch-sha"
    assert github.commits[0]["branch"] == "octopoda/sync/abc"


async def test_a_merged_sync_branch_is_never_rewritten() -> None:
    repo = binding(last_exported_version_id=V1, sync_branch="octopoda/sync/abc")
    store = FakeStore(repo)
    store.pulls[5] = PullRequest(
        org_id=ORG, repository_id=repo.id, number=5, branch="octopoda/sync/abc", state=PullRequestState.MERGED
    )
    github = FakeGitHub({"main": "main-sha", "octopoda/sync/abc": "old-sha"})
    outcome = await make_runner(store, github=github).export(ORG, repo.id)
    assert outcome.status == PUSHED
    assert github.commits[0]["branch"] == "octopoda/sync/abc-v2"
    assert github.commits[0]["base_sha"] == "main-sha"
    assert store.repository.sync_branch == "octopoda/sync/abc-v2"


async def test_an_identical_render_already_in_git_is_recorded_without_a_pr() -> None:
    store, github = FakeStore(binding()), FakeGitHub(unchanged=True)
    outcome = await make_runner(store, github=github).export(ORG, store.repository.id)
    assert outcome.status == UNCHANGED
    assert not github.prs
    assert store.repository.last_exported_version_id == V2
    assert store.repository.export_baseline is not None  # git holds it: it is the merge base


async def test_a_failing_plan_blocks_the_push() -> None:
    store, github = FakeStore(binding()), FakeGitHub()
    scanner = FakeScanner(plan=None, error={"step": "validate", "message": "Unsupported argument"})
    runner = make_runner(store, github=github, scanner=scanner)
    outcome = await runner.export(ORG, store.repository.id)
    assert outcome.status == FAILED and outcome.reason == "plan-failed"
    assert not github.commits
    assert store.repository.last_exported_version_id is None  # retried after the next version
    assert store.events[0][0] == "git.export.failed"
    # the sweeper does not re-plan the same broken version every interval; "Push now" does
    assert (await runner.export(ORG, store.repository.id)).reason == "failed-before"
    assert len(scanner.calls) == 1
    assert (await runner.export(ORG, store.repository.id, force=True)).status == FAILED
    assert len(scanner.calls) == 2


async def test_an_unavailable_sandbox_pushes_with_a_value_free_baseline() -> None:
    store, github, exporter = FakeStore(binding()), FakeGitHub(), FakeExporter()
    scanner = FakeScanner(plan=None, error={"step": "sandbox", "message": "runner unavailable"})
    outcome = await make_runner(store, github=github, scanner=scanner, exporter=exporter).export(
        ORG, store.repository.id
    )
    assert outcome.status == PUSHED
    assert exporter.baselines == [None]
    assert "not run" not in github.prs[0]["body"]  # the scan ran; only the plan did not


@pytest.mark.parametrize(
    ("version", "cursor", "reason"),
    [
        (head(age=5), {}, "settling"),
        (head(), {"last_exported_version_id": V2}, "up-to-date"),
        (head(source_commit="c0ffee"), {}, "from-git"),
    ],
)
async def test_skips(version: HeadVersion, cursor: dict[str, Any], reason: str) -> None:
    store, github = FakeStore(binding(**cursor)), FakeGitHub()
    outcome = await make_runner(store, github=github, version=version).export(ORG, store.repository.id)
    assert outcome.status == SKIPPED and outcome.reason == reason
    assert not github.commits
    if reason == "from-git":
        # loop prevention: the git-made version counts as exported, silently
        assert store.repository.last_exported_version_id == V2
        assert not store.events


async def test_push_now_ignores_the_quiet_period_and_the_toggle() -> None:
    store, github = FakeStore(binding(auto_push=False)), FakeGitHub()
    runner = make_runner(store, github=github, version=head(age=1))
    assert (await runner.export(ORG, store.repository.id)).reason == "auto-push-off"
    outcome = await runner.export(
        ORG, store.repository.id, force=True, actor=ActorRef(type="user", id="usr_1")
    )
    assert outcome.status == PUSHED


async def test_a_busy_binding_is_skipped() -> None:
    store = FakeStore(binding(), locked=True)
    assert (await make_runner(store, github=FakeGitHub()).export(ORG, store.repository.id)).reason == "busy"


async def test_without_a_github_app_the_export_is_a_dry_run() -> None:
    store = FakeStore(binding(provider=GitProvider.MOCK, installation_ref=None))
    outcome = await make_runner(store, github=None).export(ORG, store.repository.id)
    assert outcome.status == DRY_RUN
    assert store.repository.last_exported_version_id == V2
    assert store.repository.export_baseline is not None and store.repository.last_exported_sha is None


async def test_the_sweeper_only_reports_work() -> None:
    store = FakeStore(binding(last_exported_version_id=V2))
    assert await make_runner(store, github=FakeGitHub()).sweep() == []


async def test_a_version_owned_by_the_repository_code_counts_as_exported() -> None:
    store, github = FakeStore(binding()), FakeGitHub()
    outcome = await make_runner(store, github=github, exporter=FakeExporter(files={})).export(
        ORG, store.repository.id
    )
    assert outcome.status == SKIPPED and outcome.reason == "nothing-to-export"
    assert not github.commits and not store.events
    assert store.repository.last_exported_version_id == V2


# --- what the managed folder owns ------------------------------------------------------------------


def _doc(subject: UUID, refs: list[dict[str, Any]] | None = None, **extra: Any) -> RevisionDocument:
    return RevisionDocument(
        revision_id=uuid4(),
        subject_id=subject,
        subject_type="component",
        document={"sourceRefs": refs or [], **extra},
    )


def test_owned_by_folder_leaves_out_what_other_roots_define() -> None:
    platform, managed, hand, legacy = uuid4(), uuid4(), uuid4(), uuid4()
    tf = {"type": "terraform", "address": "aws_s3_bucket.b"}
    snapshot = VersionSnapshot(
        version_id=V2,
        architecture_id=ARCH,
        seq=2,
        label="v2",
        graph_revision=2,
        graph_hash="h",
        status="ready",
        parent_version_id=None,
        components=[
            _doc(platform),
            _doc(managed, [{**tf, "root": "octopoda"}]),
            _doc(hand, [{**tf, "root": "."}]),
            _doc(legacy, [tf]),
        ],
        connections=[
            RevisionDocument(uuid4(), uuid4(), "connection", {"fromId": str(platform), "toId": str(hand)}),
            RevisionDocument(uuid4(), uuid4(), "connection", {"fromId": str(platform), "toId": str(managed)}),
        ],
    )
    kept = owned_by_folder(snapshot, "octopoda/")
    assert {item.subject_id for item in kept.components} == {platform, managed}
    assert [item.document["toId"] for item in kept.connections] == [str(managed)]


# --- auto-apply guardrails and the comment ----------------------------------------------------------


def _pending(**reconcile: int) -> list[tuple[Any, dict[str, Any]]]:
    return [(None, {"findings": {"summary": {}}, "import": {"reconcile": reconcile}})]


@pytest.mark.parametrize(
    ("pending", "expected"),
    [
        (_pending(updated=3, added=1), None),
        (_pending(removed=11), "removes 11 components (limit 10)"),
        (_pending(added=100, updated=51), "151 changes (limit 150)"),
        (
            [(None, {"findings": {"summary": {"critical": 1}}, "import": {"reconcile": {}}})],
            "critical-finding",
        ),
    ],
)
def test_guardrails(pending: list[tuple[Any, dict[str, Any]]], expected: str | None) -> None:
    reason = _guardrail_reason(pending, AutoApplyGuardrails())
    assert (reason[1] if reason else None) == expected


def test_a_held_change_is_git_ahead_and_a_conflict_diverges() -> None:
    synced = binding(last_exported_version_id=V2, last_imported_sha="aaa")
    assert derive_state(synced, head(), "aaa", held=True).state == GIT_AHEAD
    assert derive_state(synced, head(), "aaa", conflict=True).state == DIVERGED


@pytest.mark.parametrize(
    ("applied", "text"),
    [
        ({"status": "applied", "versions": ["ver_1"]}, "**Applied** automatically (`ver_1`)"),
        ({"status": "conflict", "paths": ["/overrides/memory_size"]}, "`/overrides/memory_size`"),
        ({"status": "held", "reason": "first-import"}, "not applied automatically (first-import)"),
        ({"status": "off", "reason": "auto-apply-off"}, None),
    ],
)
def test_the_comment_says_what_auto_apply_did(applied: dict[str, Any], text: str | None) -> None:
    comment = render_comment(
        {"verdict": "pass", "repository": {}, "autoApply": applied}, architecture="orders"
    )
    if text is None:
        assert "automatically" not in comment and "Conflict" not in comment
    else:
        assert text in comment


def test_an_unmerged_sync_pr_is_platform_ahead() -> None:
    exported = binding(last_exported_version_id=V2, last_exported_sha="bbb", last_imported_sha="aaa")
    assert derive_state(exported, head(), "aaa").state == IN_SYNC
    open_pr = exported.model_copy(update={"pending_baseline": {"addresses": {}}})
    assert derive_state(open_pr, head(), "aaa").state == PLATFORM_AHEAD


async def test_a_change_outside_the_managed_folder_opens_no_pull_request() -> None:
    # v2 changed only the repository's own Terraform: the managed folder renders as v1 did.
    store, github = FakeStore(binding(last_exported_version_id=V1)), FakeGitHub()
    exporter = FakeExporter()
    exporter.previous = dict(exporter.files)
    outcome = await make_runner(store, github=github, exporter=exporter).export(
        ORG, store.repository.id, force=True
    )
    assert outcome.status == SKIPPED and outcome.reason == "nothing-to-export"
    assert not github.commits and not github.prs and not exporter.baselines  # not even planned
    assert store.repository.last_exported_version_id == V2
