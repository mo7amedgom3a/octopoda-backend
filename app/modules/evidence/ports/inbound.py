"""Public contract of this module: findings, estimates and the ``EvidencePort`` for agents.

Other modules (agents, mcp, git_integration) depend on this file only — never on the evidence
domain, application or infrastructure. Callers pass ids they already resolved; tenancy is checked
by the API or the consuming module.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext
from app.shared.vocabulary import ActorRef, Severity


@dataclass(frozen=True, slots=True)
class FindingDTO:
    id: UUID
    architecture_id: UUID
    version_id: UUID | None
    run_id: UUID | None
    rule_id: str
    tool: str
    severity: Severity
    title: str
    message: str
    component_id: UUID | None
    connection_id: UUID | None
    file: str | None
    line: int | None
    frameworks: tuple[str, ...]
    status: str
    first_seen_at: datetime
    last_seen_at: datetime
    #: The component/connection is gone from the architecture's newest version.
    orphaned_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class EstimateLineDTO:
    component_id: UUID | None
    label: str
    monthly_cents: int
    category: str
    is_hidden: bool
    formula: str | None = None
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class UnpricedDTO:
    component_id: str | None
    type_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class EstimateDTO:
    evidence_id: UUID | None
    version_id: UUID | None
    total_cents: int
    currency: str
    basis: str
    price_date: date
    unallocated_cents: int
    hidden_cents: int
    assumptions: dict[str, Any] = field(default_factory=dict)
    lines: tuple[EstimateLineDTO, ...] = ()


class EvidencePort(Protocol):
    """Read-only facade for agents/MCP: findings and the cost estimate of a version."""

    async def get_findings(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        version_id: UUID | None = None,
        severity: Severity | None = None,
    ) -> list[FindingDTO]: ...

    async def get_estimate(
        self, org_id: UUID, architecture_id: UUID, *, version_id: UUID | None = None
    ) -> EstimateDTO | None: ...


@dataclass(frozen=True, slots=True)
class VersionScanDTO:
    """Whether a version has evidence to compare (``scanned``: a scan finished passed/failed)."""

    version_id: UUID
    scanned: bool
    run_id: UUID | None = None
    run_status: str | None = None


@dataclass(frozen=True, slots=True)
class FindingsDeltaDTO:
    """New / fixed findings between two versions of one architecture, by stable fingerprint.

    ``complete`` is false when either side has no finished scan; the counts then compare against
    an empty set and must not be read as "nothing changed". ``truncated`` is true when a side had
    more live findings than the delta reads.
    """

    architecture_id: UUID
    base: VersionScanDTO
    head: VersionScanDTO
    new: tuple[FindingDTO, ...]
    fixed: tuple[FindingDTO, ...]
    new_by_severity: dict[str, int]
    fixed_by_severity: dict[str, int]
    unchanged: int
    waived: int
    truncated: bool = False

    @property
    def complete(self) -> bool:
        return self.base.scanned and self.head.scanned


class FindingsDeltaPort(Protocol):
    """For callers that already resolved tenancy and both versions (git_integration)."""

    async def findings_delta(
        self, org_id: UUID, architecture_id: UUID, base_version_id: UUID, head_version_id: UUID
    ) -> FindingsDeltaDTO: ...


@dataclass(frozen=True, slots=True)
class CostDeltaDTO:
    """Monthly cost of the live graph vs the graph a proposal would produce (in-house engine)."""

    current_cents: int
    proposed_cents: int
    delta_cents: int
    currency: str = "USD"


class CostDeltaPort(Protocol):
    """For callers that already resolved tenancy (a Git sync job): no actor, org-scoped."""

    async def cost_delta(self, org_id: UUID, proposal_id: UUID) -> CostDeltaDTO | None: ...


@dataclass(frozen=True, slots=True)
class SourceScanRequest:
    """Scan repository files (a Git sync) and optionally produce a credential-free plan."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    requested_by: ActorRef
    files: dict[str, str]
    include_plan: bool = True
    #: Terraform address → component id (from the head graph's import ``sourceRefs``).
    source_addresses: dict[str, str] = field(default_factory=dict)
    trigger: str = "repo-sync"


@dataclass(frozen=True, slots=True)
class SourceScanOutcome:
    run_id: UUID
    status: str  # passed | failed | error
    summary: dict[str, int]
    plan: dict[str, Any] | None = None
    plan_error: dict[str, Any] | None = None
    plan_summary: dict[str, int] | None = None
    top_findings: tuple[dict[str, Any], ...] = ()
    error: dict[str, Any] | None = None


class SourceScanPort(Protocol):
    """One sandbox pass over repository files: scanners (stored as evidence, no version) and,
    when asked, ``terraform plan`` with mock provider credentials. Returns the plan JSON."""

    async def scan(self, request: SourceScanRequest) -> SourceScanOutcome: ...


@dataclass(frozen=True, slots=True)
class DraftVerifyRequest:
    """Verify rendered HCL that is not a version yet (an agent's draft): nothing is stored."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    requested_by: ActorRef
    files: dict[str, str]
    #: Terraform address → component id (``HclModuleDTO.addresses``), to pin findings.
    addresses: dict[str, str] = field(default_factory=dict)
    scan: bool = False  # also run Checkov
    #: Also ``plan -refresh=false`` with mock credentials (needs a provider mirror in the sandbox).
    plan: bool = False
    #: ``init`` + ``validate`` (a security scan only needs the HCL: Checkov never initialises).
    validate: bool = True
    #: Also ``tflint`` with the generation rules (typed/documented variables and outputs, naming,
    #: pinned versions): a generation plan's style gate.
    lint: bool = False
    #: Also ``test`` (the module's ``tests/*.tftest.hcl``, mock providers, no credentials).
    test: bool = False
    #: Pre-allocated by the caller so the sandbox (``ws_`` of this id) is known before it starts:
    #: an agent's tool call streams that sandbox into the chat while the check runs.
    run_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class DraftVerifyOutcome:
    ok: bool  # fmt clean, init and validate passed (and no high/critical finding when scanned)
    steps: tuple[dict[str, Any], ...] = ()  # {id, ok, exitCode, timedOut}
    diagnostics: tuple[dict[str, Any], ...] = ()  # {severity, summary, detail, file, line}
    findings: tuple[dict[str, Any], ...] = ()  # {ruleId, severity, title, componentId, file, line}
    error: dict[str, Any] | None = None
    #: The tail of the sandbox session (commands, output, exit codes), redacted, for replay.
    log: str = ""
    #: ``{add, change, destroy, replace, resources: [address…], missing: [address…]}`` when a plan
    #: ran; ``{skipped: reason}`` when the sandbox could not plan.
    plan: dict[str, Any] | None = None


class DraftVerifyPort(Protocol):
    """``tofu fmt/init/validate`` (+ Checkov) on draft files in the sandbox; read-only."""

    async def verify(self, request: DraftVerifyRequest) -> DraftVerifyOutcome: ...


@dataclass(frozen=True, slots=True)
class TerminalTicketDTO:
    """A single-use ticket to attach to one scan sandbox's shell over WebSocket."""

    ticket: str
    workspace_id: str
    path: str
    url: str | None
    protocol: str
    expires_at: datetime
    ttl_seconds: int


class SandboxViewPort(Protocol):
    """Read-only tickets for a draft-verify sandbox (an agent's check): the node never forwards
    input from them, and they do not keep the sandbox alive."""

    def issue_view(self, actor: ActorContext, *, org_id: UUID, run_id: UUID) -> TerminalTicketDTO: ...


# --- a command sandbox session (the repository analyst) -------------------------------------------


@dataclass(frozen=True, slots=True)
class SandboxSessionRequest:
    """A bounded repository checkout a caller can explore and run commands in."""

    run_id: UUID
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    files: dict[str, str]
    root_path: str = "."
    #: The watched folders a write must stay inside (empty = ``root_path``).
    roots: tuple[str, ...] = ()
    image_key: str = "workbench"


@dataclass(frozen=True, slots=True)
class SandboxCommandRequest:
    """One argv to run in a session (no shell). The sandbox checks the allowlist."""

    id: str
    argv: tuple[str, ...]
    cwd: str = ""
    env: tuple[str, ...] = ()
    timeout_seconds: int = 180


@dataclass(frozen=True, slots=True)
class SandboxSessionResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_ms: int = 0


class CommandSandboxPort(Protocol):
    """Open a session over a file set, run allowlisted commands, read/write files, close it.

    Commands are argv (no shell), inside ``root_path``; the implementation enforces an allowlist and
    caps. The session is ephemeral: ``close`` destroys it.
    """

    async def open(self, request: SandboxSessionRequest) -> str: ...

    async def exec(self, session_id: str, command: SandboxCommandRequest) -> SandboxSessionResult: ...

    async def write(self, session_id: str, files: dict[str, str]) -> None: ...

    async def read(self, session_id: str, paths: Sequence[str]) -> dict[str, str]: ...

    async def close(self, session_id: str) -> None: ...


# --- org dashboards (insights) -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EstimateSummaryDTO:
    """The newest saved estimate of one architecture, with line totals by cost category."""

    architecture_id: UUID
    version_id: UUID | None
    total_cents: int
    currency: str
    price_date: date
    created_at: datetime
    by_category: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ScanSummaryDTO:
    """The newest finished run of one architecture and the live findings of its version."""

    architecture_id: UUID
    run_id: UUID
    version_id: UUID | None
    status: str
    finished_at: datetime | None
    #: Open findings by severity (every ``Severity`` value is present).
    open_by_severity: dict[str, int] = field(default_factory=dict)
    waived: int = 0


@dataclass(frozen=True, slots=True)
class RuleCountDTO:
    rule_id: str
    tool: str
    severity: Severity
    title: str
    count: int
    architectures: int


@dataclass(frozen=True, slots=True)
class ExpiringWaiverDTO:
    reason: str
    expires_at: datetime
    finding_id: UUID | None
    architecture_id: UUID | None
    rule_id: str | None
    title: str | None
    severity: Severity | None


class EvidenceStats(Protocol):
    """Batched reads for callers that already resolved the org (the insights module)."""

    async def latest_estimates(
        self, org_id: UUID, architecture_ids: Sequence[UUID]
    ) -> dict[UUID, EstimateSummaryDTO]: ...

    async def latest_scans(
        self, org_id: UUID, architecture_ids: Sequence[UUID]
    ) -> dict[UUID, ScanSummaryDTO]: ...

    async def top_rules(
        self, org_id: UUID, version_ids: Sequence[UUID], *, limit: int
    ) -> list[RuleCountDTO]: ...

    async def expiring_waivers(
        self, org_id: UUID, *, until: datetime, architecture_ids: Sequence[UUID]
    ) -> list[ExpiringWaiverDTO]: ...

    async def version_totals(
        self, org_id: UUID, architecture_id: UUID, version_ids: Sequence[UUID]
    ) -> dict[UUID, int]:
        """Newest saved estimate total per version (versions without one are absent)."""
        ...

    async def running_scans(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, UUID]:
        """Architecture -> its newest scan run that is queued or running (recent ones only)."""
        ...
