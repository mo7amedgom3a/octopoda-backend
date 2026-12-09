"""Protocols git_integration needs (implemented in ``adapters/`` or ``infrastructure/``).

Git-local DTOs only: the adapters translate evidence/terraform/warehouse contracts into these, so
nothing here imports another module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from app.modules.git_integration.domain.entities import Repository
from app.shared.authz import ActorContext
from app.shared.vocabulary import ActorRef


@dataclass(frozen=True, slots=True)
class RepoSnapshot:
    """One commit of a repository, bounded: the tree and the text files a sandbox can hold.

    ``files`` are repo-relative (the agent's view; local modules resolve). ``terraform_files`` are
    relative to ``root_path`` — the plan root — which is what the scanners and the importer consume,
    exactly like the phase-1 sync.
    """

    full_name: str
    branch: str
    commit_sha: str
    root_path: str
    files: dict[str, str]
    terraform_files: dict[str, str] = field(default_factory=dict)
    tree: tuple[str, ...] = ()  # every path in the tree, bounded (directory listing for the agent)
    skipped: tuple[str, ...] = ()  # paths not pulled (non-text, too large, over the caps)


class RepoSource(Protocol):
    """Where repository content comes from (mock fixtures, or the GitHub App installation)."""

    provider: str

    async def repositories(self) -> list[str]: ...

    async def exists(self, full_name: str) -> bool: ...

    async def fetch(
        self,
        full_name: str,
        *,
        ref: str,
        branch: str,
        root_path: str,
        installation: str | None = None,
    ) -> RepoSnapshot: ...


# --- the GitHub App side (installations, their repositories) --------------------------------------


@dataclass(frozen=True, slots=True)
class GitHubAccount:
    """An installation as GitHub describes it."""

    external_id: str
    account_login: str
    account_type: str  # 'User' | 'Organization'
    suspended: bool = False
    repository_count: int = 0


@dataclass(frozen=True, slots=True)
class GitHubRepository:
    full_name: str
    private: bool
    default_branch: str
    pushed_at: str | None = None  # ISO 8601


class GitHubApp(Protocol):
    """Installation-scoped GitHub access. Tokens are minted and cached by the implementation."""

    async def installations(self) -> list[GitHubAccount]: ...

    async def repositories(self, external_id: str) -> list[GitHubRepository]: ...

    async def default_branch(self, external_id: str, full_name: str) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ScanResult:
    run_id: UUID
    status: str
    summary: dict[str, int]
    plan: dict[str, Any] | None
    plan_error: dict[str, Any] | None
    plan_summary: dict[str, int] | None
    top_findings: tuple[dict[str, Any], ...] = ()
    error: dict[str, Any] | None = None


class RepoScanner(Protocol):
    async def scan(
        self,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        actor: ActorRef,
        files: dict[str, str],
        source_addresses: dict[str, str],
        trigger: str = "repo-sync",
    ) -> ScanResult: ...


@dataclass(frozen=True, slots=True)
class ImportResult:
    import_id: UUID
    status: str
    coverage: dict[str, int]
    unmapped: tuple[str, ...]
    change_set_id: UUID | None
    proposal_id: UUID | None
    error: dict[str, Any] | None = None
    in_sync: bool = False  # a reconcile found nothing to change (no proposal)
    reconcile: dict[str, Any] | None = None  # matched/added/updated/removed summary


class PlanImporter(Protocol):
    async def import_plan(
        self,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        actor: ActorRef,
        document: dict[str, Any],
        idempotency_key: str,
        commit_sha: str,
        branch: str,
        root_path: str,
        reconcile: bool = False,
        baseline: dict[str, Any] | None = None,
    ) -> ImportResult: ...


@dataclass(frozen=True, slots=True)
class GraphNode:
    id: str
    handle: str
    kind: str
    overrides: dict[str, Any] = field(default_factory=dict)
    addresses: tuple[str, ...] = ()  # Terraform addresses from import ``sourceRefs``


class GraphReader(Protocol):
    async def head(self, org_id: UUID, architecture_id: UUID) -> list[GraphNode]: ...

    async def proposal(self, org_id: UUID, proposal_id: UUID) -> list[GraphNode] | None: ...


@dataclass(frozen=True, slots=True)
class CostDelta:
    current_cents: int
    proposed_cents: int
    delta_cents: int
    currency: str = "USD"


class CostReader(Protocol):
    async def cost_delta(self, org_id: UUID, proposal_id: UUID) -> CostDelta | None: ...


# --- writing back to GitHub (comments, branches, pull requests) ----------------------------------


@dataclass(frozen=True, slots=True)
class CommentRef:
    id: str
    url: str | None = None


class GitHubWrite(Protocol):
    """The write verbs the module needs. Every call takes the installation that authorises it."""

    async def create_comment(
        self, *, installation: str, full_name: str, number: int, body: str
    ) -> CommentRef: ...

    async def update_comment(
        self, *, installation: str, full_name: str, comment_id: str, body: str
    ) -> CommentRef: ...

    async def head_sha(self, *, installation: str, full_name: str, branch: str) -> str | None:
        """The commit a branch points at now (``None`` when the branch does not exist)."""
        ...

    async def commit_files(
        self,
        *,
        installation: str,
        full_name: str,
        base_sha: str,
        branch: str,
        files: dict[str, str],
        message: str,
        replace_prefix: str | None = None,
    ) -> str:
        """Create (or fast-forward) ``branch`` with one commit on top of ``base_sha``; returns its sha.

        ``replace_prefix``: the folder then holds exactly ``files`` (others under it are deleted).
        An unchanged tree makes no commit and returns ``base_sha``."""
        ...

    async def open_pull_request(
        self,
        *,
        installation: str,
        full_name: str,
        head: str,
        base: str,
        title: str,
        body: str,
    ) -> PullRequestRef: ...


@dataclass(frozen=True, slots=True)
class PullRequestRef:
    number: int
    url: str | None = None
    head_sha: str | None = None


@dataclass(frozen=True, slots=True)
class FixPullRequestResult:
    opened: bool = False
    skipped: bool = False
    number: int | None = None
    url: str | None = None
    branch: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class CommentResult:
    posted: bool = False
    updated: bool = False
    skipped: bool = False
    url: str | None = None
    reason: str | None = None


class RepoPublisher(Protocol):
    """Publishes the sync report to GitHub; a failure is a note, never a failed sync."""

    async def comment(
        self, *, repository: Repository, pr_number: int, markdown: str, ci_sync_id: UUID
    ) -> CommentResult: ...

    async def open_fix_pr(
        self,
        *,
        repository: Repository,
        ci_sync_id: UUID,
        base_sha: str,
        branch: str,
        files: dict[str, str],
        title: str,
        body: str,
    ) -> FixPullRequestResult: ...

    async def open_change_pr(
        self,
        *,
        repository: Repository,
        proposal_id: UUID,
        version_id: UUID | None,
        branch: str,
        files: dict[str, str],
        title: str,
        body: str,
    ) -> FixPullRequestResult:
        """One commit on ``branch`` (from the default branch head) and a PR a person merges."""
        ...


# --- the repository analyst (A9) ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnalysisStep:
    agent: str
    action: str
    detail: str = ""
    ok: bool = True


@dataclass(frozen=True, slots=True)
class AnalysisChange:
    path: str
    status: str
    added: int = 0
    removed: int = 0


@dataclass(frozen=True, slots=True)
class RepoAnalysisRequest:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    actor: ActorRef
    repository: str
    ref: str
    branch: str
    roots: tuple[str, ...]
    files: dict[str, str]
    tree: tuple[str, ...] = ()
    prior_error: str | None = None


@dataclass(frozen=True, slots=True)
class RepoAnalysisResult:
    status: str  # clean | fixed | failed | skipped
    files: dict[str, str] | None = None
    changes: tuple[AnalysisChange, ...] = ()
    steps: tuple[AnalysisStep, ...] = ()
    summary: str | None = None
    run_id: UUID | None = None
    error: dict[str, Any] | None = None


class ProposalRenderer(Protocol):
    """Render the Terraform a proposal would produce (the module tree the repo should hold)."""

    async def render(
        self, *, org_id: UUID, architecture_id: UUID, proposal_id: UUID
    ) -> dict[str, str] | None: ...


# --- the repository analyst (A9) ------------------------------------------------------------------


class RepoAnalyst(Protocol):
    """Explore a checkout in a sandbox and fix what blocks a credential-free plan."""

    async def analyze(self, request: RepoAnalysisRequest) -> RepoAnalysisResult: ...


# --- version range (PR comment between two versions) ---------------------------------------------


@dataclass(frozen=True, slots=True)
class VersionInfo:
    id: UUID
    seq: int
    label: str


@dataclass(frozen=True, slots=True)
class VersionEdge:
    source: str  # handle
    target: str  # handle
    intent: str


@dataclass(frozen=True, slots=True)
class VersionContents:
    nodes: list[GraphNode]
    edges: list[VersionEdge]


class VersionReader(Protocol):
    async def resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionInfo | None: ...

    async def contents(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> VersionContents: ...


@dataclass(frozen=True, slots=True)
class DeltaFinding:
    severity: str
    rule_id: str
    title: str
    file: str | None = None
    line: int | None = None
    component_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class FindingsDelta:
    base_scanned: bool
    head_scanned: bool
    new: tuple[DeltaFinding, ...]
    fixed: tuple[DeltaFinding, ...]
    new_by_severity: dict[str, int]
    fixed_by_severity: dict[str, int]
    unchanged: int
    waived: int
    truncated: bool = False


class FindingsDeltaReader(Protocol):
    async def delta(
        self, org_id: UUID, architecture_id: UUID, base_version_id: UUID, head_version_id: UUID
    ) -> FindingsDelta: ...


class EstimateReader(Protocol):
    async def total_cents(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None: ...


__all__ = [
    "AnalysisChange",
    "AnalysisStep",
    "CommentRef",
    "CommentResult",
    "CostDelta",
    "CostReader",
    "DeltaFinding",
    "EstimateReader",
    "FindingsDelta",
    "FindingsDeltaReader",
    "FixPullRequestResult",
    "GitHubAccount",
    "GitHubApp",
    "GitHubRepository",
    "GitHubWrite",
    "GraphNode",
    "GraphReader",
    "ImportResult",
    "OpenProposals",
    "PlanImporter",
    "ProposalRenderer",
    "PullRequestRef",
    "RepoAnalysisRequest",
    "RepoAnalysisResult",
    "RepoAnalyst",
    "RepoPublisher",
    "RepoScanner",
    "RepoSnapshot",
    "RepoSource",
    "ScanResult",
    "VersionContents",
    "VersionEdge",
    "VersionInfo",
    "VersionReader",
]


# --- two-way sync: export, version links, auto-apply -----------------------------------------------


@dataclass(frozen=True, slots=True)
class RenderedExport:
    """A version rendered for the managed folder (paths relative to it)."""

    version_id: UUID
    seq: int
    files: dict[str, str]
    addresses: dict[str, UUID]  # rendered address → component id


class ManagedExporter(Protocol):
    async def render_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, managed_root: str
    ) -> RenderedExport | None:
        """Only what ``managed_root`` owns (components another root defines are left out);
        ``None`` when nothing is left."""
        ...

    async def baseline(
        self, plan_document: dict[str, Any] | None, addresses: dict[str, UUID], files: dict[str, str]
    ) -> dict[str, Any]:
        """The merge base stored with the export (``ExportBaseline.to_dict()``)."""
        ...


@dataclass(frozen=True, slots=True)
class HeadVersion:
    id: UUID
    seq: int
    created_at: datetime
    source_commit: str | None = None


class VersionLinker(Protocol):
    async def latest(self, org_id: UUID, architecture_id: UUID) -> HeadVersion | None: ...

    async def link_commit(self, org_id: UUID, architecture_id: UUID, version_id: UUID, sha: str) -> bool: ...

    async def revision_of(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None: ...


@dataclass(frozen=True, slots=True)
class AppliedProposal:
    applied: bool
    version_id: UUID | None = None
    reason: str | None = None  # why not: 'conflict' | 'rejected' | 'not-open' | 'forbidden' | …
    message: str | None = None
    paths: tuple[str, ...] = ()


class OpenProposals(Protocol):
    """Which proposals on an architecture a person has not decided yet."""

    async def open_ids(self, org_id: UUID, architecture_id: UUID) -> set[UUID]: ...


class ProposalApplier(Protocol):
    """Accept a git-origin import as the system (auto-apply on merge); never a person's proposal."""

    async def accept(
        self,
        org_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID,
        *,
        repository: str,
        since_revision: int | None,
    ) -> AppliedProposal:
        """``since_revision``: platform edits after it (not exported yet) that the import touches
        make it a conflict."""
        ...


# --- repository onboarding: agent runs (G2) ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OnboardingRunRequest:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    architecture: str
    agent: str  # 'planner' (design) | 'assess'
    text: str
    context: dict[str, Any]
    idempotency_key: str
    title: str | None = None
    region: str | None = None


@dataclass(frozen=True, slots=True)
class OnboardingRunRef:
    session_id: UUID
    run_id: UUID


@dataclass(frozen=True, slots=True)
class OnboardingRunState:
    status: str  # running | succeeded | failed | interrupted | cancelled
    proposal_id: UUID | None = None
    report: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    reply: str | None = None


class OnboardingAgents(Protocol):
    """Start an agent run as the person who connected the repository, and read how it ended."""

    async def start(self, actor: ActorContext, request: OnboardingRunRequest) -> OnboardingRunRef: ...

    async def state(self, run_id: UUID) -> OnboardingRunState | None: ...
