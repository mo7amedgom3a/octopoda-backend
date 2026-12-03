"""Evidence use cases: start/queue a scan, read runs, findings and estimates.

The API layer commits; these services only flush. The runner commits its own phases so a long scan
never holds the request transaction open.
"""

import hashlib
from datetime import datetime
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.exceptions import WorkflowAlreadyStartedError

from app.core.config import Settings
from app.core.db import idempotency as keys
from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.core.temporal.client import get_temporal_client
from app.core.temporal.contracts import EVIDENCE_SCAN_PROFILE
from app.modules.evidence.application.dto import EstimateView, FindingPage, RunView
from app.modules.evidence.application.policy import (
    ERROR_CURSOR,
    ERROR_ESTIMATE,
    ERROR_IDEMPOTENCY,
    ERROR_NOT_FOUND,
    ERROR_SANDBOX,
    ensure_project_visible,
    require_read,
    require_run,
)
from app.modules.evidence.application.runner import RunRunner, start_in_process
from app.modules.evidence.domain.delta import diff_findings
from app.modules.evidence.domain.entities import CostEstimate, CostLine, Finding, Run
from app.modules.evidence.domain.repositories import (
    CostEstimateRepository,
    FindingRepository,
    FindingWaiverRepository,
    RunRepository,
    RunStepRepository,
)
from app.modules.evidence.domain.value_objects import FindingStatus, RunKind, RunStatus
from app.modules.evidence.ports.inbound import (
    EstimateDTO,
    EstimateLineDTO,
    FindingDTO,
    FindingsDeltaDTO,
    VersionScanDTO,
)
from app.modules.evidence.ports.outbound import (
    ArchitectureReader,
    ArtifactRef,
    ArtifactStore,
    VersionGraphSource,
    VersionRef,
    VersionResolver,
)
from app.shared.audit import AuditAction, AuditEntry, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow
from app.shared.pagination import clamp_limit, decode_cursor, encode_cursor
from app.shared.sync import NullSyncReporter, SyncComponent, SyncReporter, SyncStart
from app.shared.vocabulary import ActorRef, ActorType, Severity

MAX_IDEMPOTENCY_KEY = 255
PORT_PAGE_SIZE = 500
AUTO_TRIGGER = "version.created"
AUTO_SCAN_ACTOR = ActorRef(type=ActorType.SYSTEM, id="auto-scan", name="Auto-scan")
#: Live findings read per side of a delta; more than this sets ``truncated``.
DELTA_LIMIT = 2000
_SCANNED = (RunStatus.PASSED, RunStatus.FAILED)


class SandboxUnavailableError(OctopodaError):
    status_code = 503
    code = ERROR_SANDBOX


def scan_attempt_key(component: SyncComponent, run_id: UUID) -> str:
    """Sync Health attempt key of one scan run (opened by ``start``, closed by the pipeline)."""
    return f"{component.value}-{run_id}"


class RunService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        runs: RunRepository,
        versions: VersionGraphSource,
        runner: RunRunner,
        settings: Settings,
        audit: AuditTrail | None = None,
        sync: SyncReporter | None = None,
    ) -> None:
        self._audit = audit or NullAuditTrail()
        self._sync = sync or NullSyncReporter()
        self._session = session
        self._runs = runs
        self._versions = versions
        self._runner = runner
        self._settings = settings

    # --- start ---------------------------------------------------------------------------------

    async def start(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        idempotency_key: str,
    ) -> Run:
        require_run(actor)
        ensure_project_visible(actor, project_id)
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise OctopodaError(
                "An Idempotency-Key header (1..255 chars) is required",
                status_code=422,
                code="OCTO_EV_422_IDEMPOTENCY",
            )
        scope = f"POST /v1/architectures/{architecture_id}/versions/{version_id}/runs"
        request_hash = hashlib.sha256(f"{version_id}:scan:{EVIDENCE_SCAN_PROFILE}:v1".encode()).hexdigest()
        replay = await self._replay(actor, scope, idempotency_key, request_hash)
        if replay is not None:
            return replay

        run = await self._create_run(
            actor.org_id, project_id, architecture_id, version_id, requested_by=actor.actor, trigger="manual"
        )
        if run is None:
            raise NotFoundError("Version not found", code=ERROR_NOT_FOUND)
        await keys.store_response(
            self._session,
            org_id=actor.org_id,
            scope=scope,
            key=idempotency_key,
            request_hash=request_hash,
            response={"runId": encode(IdPrefix.RUN, run.id)},
        )
        return run

    async def start_auto(
        self, *, org_id: UUID, project_id: UUID, architecture_id: UUID, version_id: UUID
    ) -> Run | None:
        """Auto-scan of a new version (the sweeper already checked the project's opt-in and that
        the version has no run). ``None`` when the version vanished. Call ``enqueue`` after commit."""
        return await self._create_run(
            org_id,
            project_id,
            architecture_id,
            version_id,
            requested_by=AUTO_SCAN_ACTOR,
            trigger=AUTO_TRIGGER,
        )

    async def _create_run(
        self,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        requested_by: ActorRef,
        trigger: str,
    ) -> Run | None:
        graph = await self._versions.snapshot(org_id, architecture_id, version_id)
        if graph is None:
            return None
        run = Run(
            org_id=org_id,
            architecture_id=architecture_id,
            version_id=version_id,
            graph_revision=graph.graph_revision,
            kind=RunKind.SCAN,
            trigger=trigger,
            status=RunStatus.QUEUED,
            requested_by=requested_by,
            tool_versions={},
            artifacts=[],
        )
        if self._settings.evidence_temporal_enabled:
            run.workflow_id = f"evidence-{run.id}"
        await self._runs.insert(run)
        await self._audit.record(
            AuditEntry(
                org_id=org_id,
                actor=requested_by,
                action=AuditAction.SCAN_STARTED,
                subject_type="run",
                subject_id=encode(IdPrefix.RUN, run.id),
                project_id=project_id,
                architecture_id=architecture_id,
                detail={
                    "versionId": encode(IdPrefix.VERSION, version_id),
                    "profile": EVIDENCE_SCAN_PROFILE,
                    "trigger": trigger,
                },
            )
        )
        for component in (SyncComponent.SCANNERS, SyncComponent.COST):
            await self._sync.start(
                SyncStart(
                    org_id=org_id,
                    project_id=project_id,
                    component=component,
                    trigger="scan.run" if trigger == "manual" else trigger,
                    architecture_id=architecture_id,
                    idempotency_key=scan_attempt_key(component, run.id),
                )
            )
        return run

    async def _replay(
        self, actor: ActorContext, scope: str, idempotency_key: str, request_hash: str
    ) -> Run | None:
        stored = await keys.get_response(self._session, org_id=actor.org_id, scope=scope, key=idempotency_key)
        if stored is None:
            return None
        if stored.request_hash != request_hash:
            raise ConflictError("This Idempotency-Key was used for a different run", code=ERROR_IDEMPOTENCY)
        run_id = (stored.response or {}).get("runId")
        if not isinstance(run_id, str):
            return None
        try:
            found = await self._runs.get(decode(run_id, IdPrefix.RUN))
        except ValueError:
            return None
        return found

    async def enqueue(self, run: Run) -> None:
        """Start the scan after the run row is committed; a replay never starts a second run."""
        await enqueue_run(run, settings=self._settings, runner=self._runner)


async def enqueue_run(run: Run, *, settings: Settings, runner: RunRunner) -> None:
    """Start the scan after the run row is committed; a replay never starts a second run."""
    if run.status != RunStatus.QUEUED:
        return
    backend = settings.evidence_sandbox_backend
    if settings.environment in {"staging", "production"} and backend not in {"execution", "http"}:
        raise SandboxUnavailableError("Scans must run in the execution sandbox in staging/production")
    if backend == "http":
        # The sandbox is remote (the execution node's HTTP API); no Temporal on this control plane.
        start_in_process(runner, run.id)
        return
    if settings.evidence_temporal_enabled:
        if backend == "execution" and not settings.execution_enabled:
            raise SandboxUnavailableError("Sandboxes are disabled on this deployment")
        client = get_temporal_client()
        if client is None:
            raise SandboxUnavailableError("Temporal is not connected; cannot start the scan")
        try:
            await client.start_workflow(
                "ScanWorkflow",
                {
                    "run_id": str(run.id),
                    "sandbox_backend": backend,
                    "execution_task_queue": settings.execution_task_queue,
                    "main_task_queue": settings.temporal_task_queue,
                    "actor": run.requested_by.model_dump(by_alias=True, mode="json"),
                    "ttl_seconds": settings.evidence_scan_ttl_seconds,
                },
                id=run.workflow_id or f"evidence-{run.id}",
                task_queue=settings.temporal_task_queue,
            )
        except WorkflowAlreadyStartedError:
            return
        return
    if backend == "execution":
        raise SandboxUnavailableError("The execution sandbox backend requires evidence_temporal_enabled=true")
    start_in_process(runner, run.id)


class ReadService:
    def __init__(
        self,
        *,
        runs: RunRepository,
        steps: RunStepRepository,
        findings: FindingRepository,
        waivers: FindingWaiverRepository,
        costs: CostEstimateRepository,
        architectures: ArchitectureReader,
        artifacts: ArtifactStore | None = None,
        versions: VersionResolver | None = None,
    ) -> None:
        self._versions = versions
        self._runs = runs
        self._steps = steps
        self._findings = findings
        self._waivers = waivers
        self._costs = costs
        self._architectures = architectures
        self._artifacts = artifacts

    # --- API reads -----------------------------------------------------------------------------

    async def run_view(self, actor: ActorContext, run: Run) -> RunView:
        require_read(actor)
        scope = await self._architectures.scope(run.org_id, run.architecture_id)
        if scope is None:
            raise NotFoundError("Run not found", code=ERROR_NOT_FOUND)
        ensure_project_visible(actor, scope.project_id)
        steps = await self._steps.list_for_run(run.id)
        summary: dict[str, int] = {}
        total: int | None = None
        if run.version_id is not None:
            summary = await self._findings.summary(
                run.org_id, run.architecture_id, run.version_id, status=FindingStatus.OPEN
            )
            estimate = await self._costs.latest(run.org_id, run.architecture_id, run.version_id)
            total = estimate.total_cents if estimate is not None else None
        return RunView(run=run, steps=tuple(steps), findings=summary, estimate_total_cents=total)

    async def findings(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        architecture_id: UUID,
        version_id: UUID | None,
        severity: Severity | None,
        cursor: str | None,
        limit: int | None,
    ) -> FindingPage:
        require_read(actor)
        ensure_project_visible(actor, project_id)
        now = utcnow()
        await self._findings.refresh_waivers(actor.org_id, now)
        resolved = version_id or await self._latest_version(actor.org_id, architecture_id)
        if resolved is None:
            return FindingPage(data=(), next_cursor=None, summary={})
        after = _cursor_key(cursor)
        page_size = clamp_limit(limit)
        rows = await self._findings.find(
            actor.org_id,
            architecture_id,
            resolved,
            severity=severity,
            status=FindingStatus.OPEN,
            after=after,
            limit=page_size + 1,
        )
        page, has_more = rows[:page_size], len(rows) > page_size
        next_cursor = (
            encode_cursor(page[-1].created_at, encode(IdPrefix.FINDING, page[-1].id))
            if has_more and page
            else None
        )
        summary = await self._findings.summary(
            actor.org_id, architecture_id, resolved, status=FindingStatus.OPEN
        )
        waivers = await self._waivers.active_for_fingerprints(
            actor.org_id, [finding.fingerprint for finding in page], at=now
        )
        return FindingPage(data=tuple(page), next_cursor=next_cursor, summary=summary, waivers=waivers)

    async def estimate(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        architecture_id: UUID,
        version_id: UUID | None,
    ) -> EstimateView:
        require_read(actor)
        ensure_project_visible(actor, project_id)
        resolved = version_id or await self._latest_version(actor.org_id, architecture_id)
        estimate = (
            await self._costs.latest(actor.org_id, architecture_id, resolved)
            if resolved is not None
            else None
        )
        if estimate is None:
            raise NotFoundError("No estimate for this architecture yet", code=ERROR_ESTIMATE)
        return EstimateView(estimate=estimate, lines=tuple(await self._costs.lines_for(estimate.id)))

    async def delta(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        architecture_id: UUID,
        base_ref: str,
        head_ref: str,
    ) -> tuple[VersionRef, VersionRef, FindingsDeltaDTO]:
        """``GET /architectures/{a}/findings/delta?from=&to=`` (refs: ``ver_…``, ``3`` or ``v3``)."""
        require_read(actor)
        ensure_project_visible(actor, project_id)
        base = await self._resolve(actor.org_id, architecture_id, base_ref)
        head = await self._resolve(actor.org_id, architecture_id, head_ref)
        await self._findings.refresh_waivers(actor.org_id, utcnow())
        return base, head, await self._delta(actor.org_id, architecture_id, base.id, head.id)

    # --- FindingsDeltaPort ---------------------------------------------------------------------

    async def findings_delta(
        self, org_id: UUID, architecture_id: UUID, base_version_id: UUID, head_version_id: UUID
    ) -> FindingsDeltaDTO:
        await self._findings.refresh_waivers(org_id, utcnow())
        return await self._delta(org_id, architecture_id, base_version_id, head_version_id)

    async def _delta(
        self, org_id: UUID, architecture_id: UUID, base_version_id: UUID, head_version_id: UUID
    ) -> FindingsDeltaDTO:
        before = await self._findings.live_for_version(
            org_id, architecture_id, base_version_id, limit=DELTA_LIMIT
        )
        after = await self._findings.live_for_version(
            org_id, architecture_id, head_version_id, limit=DELTA_LIMIT
        )
        delta = diff_findings(before, after)
        return FindingsDeltaDTO(
            architecture_id=architecture_id,
            base=await self._scan_state(org_id, architecture_id, base_version_id),
            head=await self._scan_state(org_id, architecture_id, head_version_id),
            new=tuple(_finding_dto(finding) for finding in delta.new),
            fixed=tuple(_finding_dto(finding) for finding in delta.fixed),
            new_by_severity=delta.new_by_severity,
            fixed_by_severity=delta.fixed_by_severity,
            unchanged=delta.unchanged,
            waived=delta.waived,
            truncated=len(before) >= DELTA_LIMIT or len(after) >= DELTA_LIMIT,
        )

    async def _scan_state(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> VersionScanDTO:
        run = await self._runs.latest_for_version(org_id, architecture_id, version_id)
        return VersionScanDTO(
            version_id=version_id,
            scanned=run is not None and run.status in _SCANNED,
            run_id=run.id if run is not None else None,
            run_status=run.status.value if run is not None else None,
        )

    async def _resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionRef:
        found = (
            await self._versions.resolve(org_id, architecture_id, ref) if self._versions is not None else None
        )
        if found is None:
            raise NotFoundError(f"Version {ref!r} not found", code=ERROR_NOT_FOUND)
        return found

    # --- EvidencePort --------------------------------------------------------------------------

    async def get_findings(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        version_id: UUID | None = None,
        severity: Severity | None = None,
    ) -> list[FindingDTO]:
        await self._findings.refresh_waivers(org_id, utcnow())
        resolved = version_id or await self._latest_version(org_id, architecture_id)
        if resolved is None:
            return []
        rows = await self._findings.find(
            org_id,
            architecture_id,
            resolved,
            severity=severity,
            status=FindingStatus.OPEN,
            after=None,
            limit=PORT_PAGE_SIZE,
        )
        return [_finding_dto(row) for row in rows]

    async def artifact(
        self, actor: ActorContext, run: Run, name: str, *, redirect: bool = True
    ) -> tuple[bytes | None, str | None]:
        require_read(actor)
        scope = await self._architectures.scope(run.org_id, run.architecture_id)
        if scope is None:
            raise NotFoundError("Run not found", code=ERROR_NOT_FOUND)
        ensure_project_visible(actor, scope.project_id)
        stored = next((item for item in run.artifacts if item.name == name), None)
        if stored is None or self._artifacts is None:
            raise NotFoundError("Artifact not found", code=ERROR_NOT_FOUND)
        key = stored.key or urlparse(stored.uri).path.lstrip("/")
        reference = ArtifactRef(
            name=stored.name,
            uri=stored.uri,
            key=key,
            sha256=stored.sha256 or "",
            size_bytes=stored.size_bytes or 0,
        )
        url = await self._artifacts.signed_url(reference, ttl_seconds=600) if redirect else None
        if url is not None:
            return None, url
        data = await self._artifacts.read(reference)
        if data is None:
            raise NotFoundError("Artifact not found", code=ERROR_NOT_FOUND)
        return data, None

    async def get_estimate(
        self, org_id: UUID, architecture_id: UUID, *, version_id: UUID | None = None
    ) -> EstimateDTO | None:
        resolved = version_id or await self._latest_version(org_id, architecture_id)
        estimate = (
            await self._costs.latest(org_id, architecture_id, resolved) if resolved is not None else None
        )
        if estimate is None:
            return None
        lines = await self._costs.lines_for(estimate.id)
        return _estimate_dto(estimate, lines)

    # --- helpers -------------------------------------------------------------------------------

    async def _latest_version(self, org_id: UUID, architecture_id: UUID) -> UUID | None:
        run = await self._runs.latest(org_id, architecture_id, completed_only=True)
        return run.version_id if run is not None else None


def _cursor_key(cursor: str | None) -> tuple[datetime, UUID] | None:
    if not cursor:
        return None
    try:
        created_at, public_id = decode_cursor(cursor)
        return (created_at, decode(public_id, IdPrefix.FINDING))
    except ValueError as exc:
        raise OctopodaError("Malformed cursor", status_code=422, code=ERROR_CURSOR) from exc


def _finding_dto(finding: Finding) -> FindingDTO:
    return FindingDTO(
        id=finding.id,
        architecture_id=finding.architecture_id,
        version_id=finding.version_id,
        run_id=finding.run_id,
        rule_id=finding.rule_id,
        tool=finding.tool.value,
        severity=finding.severity,
        title=finding.title,
        message=finding.message,
        component_id=finding.component_id,
        connection_id=finding.connection_id,
        file=finding.file,
        line=finding.line,
        frameworks=tuple(finding.frameworks),
        status=finding.status.value,
        first_seen_at=finding.first_seen_at,
        last_seen_at=finding.last_seen_at,
        orphaned_at=finding.orphaned_at,
    )


def _estimate_dto(estimate: CostEstimate, lines: list[CostLine]) -> EstimateDTO:
    usage_lines: list[EstimateLineDTO] = []
    for line in lines:
        usage = line.usage or {}
        usage_lines.append(
            EstimateLineDTO(
                component_id=line.component_id,
                label=line.label,
                monthly_cents=line.monthly_cents,
                category=str(usage.get("category") or ""),
                is_hidden=bool(usage.get("hidden")),
                formula=str(usage["formula"]) if usage.get("formula") else None,
                hint=str(usage["hint"]) if usage.get("hint") else None,
            )
        )
    return EstimateDTO(
        evidence_id=estimate.evidence_id,
        version_id=estimate.version_id,
        total_cents=estimate.total_cents,
        currency=estimate.currency,
        basis=estimate.basis.value,
        price_date=estimate.price_date,
        unallocated_cents=estimate.unallocated_cents,
        hidden_cents=estimate.assumptions.hidden_cents,
        assumptions=estimate.assumptions.model_dump(by_alias=True, mode="json"),
        lines=tuple(usage_lines),
    )


__all__ = ["ReadService", "RunService", "SandboxUnavailableError", "enqueue_run"]
