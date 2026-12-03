"""The scan pipeline: prepare a version, run the sandbox, ingest normalized evidence.

``prepare`` is deterministic and does no sandbox work; it can run in an activity and return a
JSON-safe ``ScanPlan``. ``ingest`` is the only writer of findings/cost and is idempotent: evidence
keys are content-addressed and findings are upserted per ``(org, version, fingerprint)``.
"""

import re
import shutil
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.core.ids import IdPrefix, encode
from app.modules.evidence.application.artifacts import TERMINAL_LOG_NAME, sanitize, terminal_log
from app.modules.evidence.application.cost_snapshot import build_cost_snapshot
from app.modules.evidence.application.normalizers import checkov, opa, tflint, trivy
from app.modules.evidence.application.normalizers.base import (
    NORMALIZER_VERSION,
    MalformedToolOutputError,
    NormalizedResult,
    RunContext,
    canonical_key,
)
from app.modules.evidence.application.targets import SourceMap
from app.modules.evidence.domain.entities import (
    Evidence,
    EvidenceTarget,
    Finding,
    Run,
    RunStep,
)
from app.modules.evidence.domain.repositories import (
    CostEstimateRepository,
    EvidenceRepository,
    EvidenceTargetRepository,
    FindingRepository,
    RunRepository,
    RunStepRepository,
)
from app.modules.evidence.domain.value_objects import (
    Artifact,
    EvidenceType,
    FindingStatus,
    RunStatus,
    StepStatus,
    TargetType,
    Tool,
)
from app.modules.evidence.ports.outbound import (
    ArchitectureReader,
    ArtifactStore,
    CommandResult,
    HclRenderer,
    Pricer,
    SandboxCommand,
    SandboxResult,
    ScanPlan,
    VersionGraphSource,
)
from app.shared.clock import utcnow
from app.shared.sync import NullSyncReporter, SyncComponent, SyncFinish, SyncOutcome, SyncReporter

STEPS: tuple[str, ...] = ("render", "fmt", "checkov", "trivy", "tflint", "opa", "cost")
_TOOL_SPECS: tuple[tuple[Tool, str, str, bool], ...] = (
    # tool, step/command id, version-command id, required
    (Tool.CHECKOV, "checkov", "checkov_version", True),
    (Tool.TRIVY, "trivy", "trivy_version", False),
    (Tool.TFLINT, "tflint", "tflint_version", False),
    (Tool.OPA, "opa", "opa_version", False),
)
_ACCEPTED_EXITS: dict[Tool, set[int]] = {
    Tool.CHECKOV: {0, 1},  # 1 == findings
    Tool.TRIVY: {0, 1},
    Tool.TFLINT: {0, 1, 2, 3},  # TFLint returns 2/3 when issues/errors were produced
    Tool.OPA: {0, 1},
}
_NORMALIZERS: dict[Tool, Callable[..., NormalizedResult]] = {
    Tool.CHECKOV: checkov.normalize,
    Tool.TRIVY: trivy.normalize,
    Tool.TFLINT: tflint.normalize,
    Tool.OPA: opa.normalize,
}
FMT_TIMEOUT_SECONDS = 120
CHECKOV_TIMEOUT_SECONDS = 300
TOOL_TIMEOUT_SECONDS = 300
OPA_POLICY_DIR_DEFAULT = "/opt/octopoda/policies"
TFLINT_CONFIG = "/opt/tflint/.tflint.hcl"
TFLINT_PLUGIN_DIR = "/opt/tflint/plugins"
TOOL_NOT_FOUND_EXIT = 127
_CHECKOV_FILTER = (
    "import json;"
    "d=json.load(open('checkov-out/results_json.json'));"
    "f=d.get('results',{}).get('failed_checks',[]);"
    "keys=('check_id','check_name','severity','resource','file_path','file_line_range',"
    "'check_type','guideline');"
    "print(json.dumps({'results':{'failed_checks':"
    "[{k:c.get(k) for k in keys if k in c} for c in f]}},separators=(',',':')))"
)


class RunNotRunnableError(Exception):
    """The run is missing, finished, or its version/architecture is gone."""


def public(prefix: IdPrefix, value: UUID) -> str:
    return encode(prefix, value)


def _step(steps: Sequence[RunStep], name: str) -> RunStep | None:
    return next((step for step in steps if step.name == name), None)


def _command(result: SandboxResult | None, command_id: str) -> CommandResult | None:
    return result.command(command_id) if result is not None else None


def _now() -> datetime:
    return utcnow()


_VERSION = re.compile(r"\d+\.\d+(?:\.\d+)?")


def _version_of(result: SandboxResult | None, command_id: str) -> str:
    command = _command(result, command_id)
    if command is None or command.timed_out:
        return "unknown"
    match = _VERSION.search(command.stdout)
    return match.group(0) if match else "unknown"


def build_commands(
    *,
    backend: str,
    fmt_timeout: int,
    checkov_timeout: int,
    opa_policy_dir: str | None = None,
) -> tuple[SandboxCommand, ...]:
    """The toolchain. Checkov is required; Trivy/TFLint/OPA are optional steps.

    Checkov exit 1 means findings, not a failed scan. OPA only runs when a policy directory is
    configured, because an empty policy set is a skip, not a finding.
    """
    # `execution` and `http` run in the scanner image (OpenTofu); a local subprocess uses whatever
    # is on this host (tofu preferred, terraform as the fallback).
    remote = backend in {"execution", "http"}
    iac = "tofu" if remote or shutil.which("tofu") is not None else "terraform"
    commands = [
        SandboxCommand(
            id="fmt",
            argv=(iac, "fmt", "-check", "-recursive"),
            timeout_seconds=fmt_timeout,
        ),
        SandboxCommand(id="iac_version", argv=(iac, "version"), timeout_seconds=30),
        SandboxCommand(id="checkov_version", argv=("checkov", "--version"), timeout_seconds=30),
        SandboxCommand(
            id="checkov",
            argv=(
                "checkov",
                "-d",
                ".",
                "--framework",
                "terraform",
                "--output",
                "json",
                "--output-file-path",
                "checkov-out",
                "--compact",
                "--quiet",
                "--skip-download",
            ),
            timeout_seconds=checkov_timeout,
        ),
        # Checkov writes one large JSON document; a single write through a sandbox pipe can be
        # truncated. Read the file and emit only the safe failed-check fields, well under the cap.
        SandboxCommand(
            id="checkov_filter",
            argv=("python", "-c", _CHECKOV_FILTER),
            timeout_seconds=30,
        ),
        SandboxCommand(id="trivy_version", argv=("trivy", "--version"), timeout_seconds=30),
        SandboxCommand(
            id="trivy",
            argv=("trivy", "config", ".", "--format", "json", "--quiet"),
            timeout_seconds=TOOL_TIMEOUT_SECONDS,
        ),
        SandboxCommand(id="tflint_version", argv=("tflint", "--version"), timeout_seconds=30),
        SandboxCommand(
            id="tflint",
            argv=(
                "tflint",
                "--format",
                "json",
                "--recursive",
                "--config",
                TFLINT_CONFIG,
            ),
            env=(f"TFLINT_PLUGIN_DIR={TFLINT_PLUGIN_DIR}",),
            timeout_seconds=TOOL_TIMEOUT_SECONDS,
        ),
    ]
    if opa_policy_dir:
        commands.extend(
            [
                SandboxCommand(id="opa_version", argv=("conftest", "--version"), timeout_seconds=30),
                SandboxCommand(
                    id="opa",
                    argv=(
                        "conftest",
                        "test",
                        ".",
                        "--output",
                        "json",
                        "--policy",
                        opa_policy_dir,
                    ),
                    timeout_seconds=TOOL_TIMEOUT_SECONDS,
                ),
            ]
        )
    return tuple(commands)


class ScanPipeline:
    def __init__(
        self,
        session: AsyncSession,
        *,
        runs: RunRepository,
        steps: RunStepRepository,
        evidence: EvidenceRepository,
        targets: EvidenceTargetRepository,
        findings: FindingRepository,
        costs: CostEstimateRepository,
        renderer: HclRenderer,
        versions: VersionGraphSource,
        pricer: Pricer,
        architectures: ArchitectureReader,
        sandbox_backend: str,
        fmt_timeout: int = FMT_TIMEOUT_SECONDS,
        checkov_timeout: int = CHECKOV_TIMEOUT_SECONDS,
        opa_policy_dir: str | None = None,
        artifacts: ArtifactStore | None = None,
        sync: SyncReporter | None = None,
    ) -> None:
        self._sync = sync or NullSyncReporter()
        self._session = session
        self._runs = runs
        self._steps = steps
        self._evidence = evidence
        self._targets = targets
        self._findings = findings
        self._costs = costs
        self._renderer = renderer
        self._versions = versions
        self._pricer = pricer
        self._architectures = architectures
        self._backend = sandbox_backend
        self._fmt_timeout = fmt_timeout
        self._checkov_timeout = checkov_timeout
        self._opa_policy_dir = opa_policy_dir
        self._artifacts = artifacts

    # Read-only access for the source scanner, which drives the same repositories.
    @property
    def runs(self) -> RunRepository:
        return self._runs

    @property
    def steps(self) -> RunStepRepository:
        return self._steps

    @property
    def findings(self) -> FindingRepository:
        return self._findings

    # --- prepare -------------------------------------------------------------------------------

    async def prepare(self, run_id: UUID) -> ScanPlan:
        run = await self._runs.get(run_id)
        if run is None:
            raise RunNotRunnableError("run not found")
        if run.status in {RunStatus.PASSED, RunStatus.FAILED, RunStatus.ERROR, RunStatus.CANCELLED}:
            raise RunNotRunnableError("run is already finished")
        scope = await self._architectures.scope(run.org_id, run.architecture_id)
        if scope is None:
            raise RunNotRunnableError("architecture not found")
        module = await self._renderer.render(run.org_id, run.architecture_id, plan_version(run))
        if module is None:
            raise RunNotRunnableError("version not found")
        graph = await self._versions.snapshot(run.org_id, run.architecture_id, plan_version(run))
        if graph is None:
            raise RunNotRunnableError("version not found")

        steps = await self._steps.ensure(
            [
                RunStep(
                    org_id=run.org_id,
                    run_id=run.id,
                    name=name,
                    status=StepStatus.PENDING,
                    attempt=1,
                )
                for name in STEPS
            ]
        )
        render = _step(steps, "render")
        now = _now()
        if render is not None:
            render.status = StepStatus.PASSED
            render.started_at = render.started_at or now
            render.finished_at = now
            render.duration_ms = 0
            render.output = {"diagnostics": list(module.diagnostics), "components": len(module.addresses)}
            await self._steps.update(render)

        run.status = RunStatus.RUNNING
        run.started_at = run.started_at or now
        run.graph_revision = graph.graph_revision
        run.plan_summary = None
        await self._runs.update(run)
        await outbox.write(
            self._session,
            _event(
                run,
                "job.progress",
                {
                    "runId": public(IdPrefix.RUN, run.id),
                    "step": "render",
                    "status": "passed",
                    "percent": 25,
                },
            ),
        )
        return ScanPlan(
            run_id=str(run.id),
            # The node sleeps the sandbox under this id; deriving it from the run lets the API mint
            # a terminal ticket without a round-trip to the node.
            workspace_id=encode(IdPrefix.WORKSPACE, run.id),
            # The execution module resolves tenant ids from public ids, like every other port.
            org_id=public(IdPrefix.ORGANIZATION, run.org_id),
            architecture_id=public(IdPrefix.ARCHITECTURE, run.architecture_id),
            project_id=public(IdPrefix.PROJECT, scope.project_id),
            version_id=public(IdPrefix.VERSION, plan_version(run)),
            graph_revision=graph.graph_revision,
            observed_at=now.isoformat(),
            sandbox_backend=self._backend,
            files=dict(module.files),
            commands=build_commands(
                backend=self._backend,
                fmt_timeout=self._fmt_timeout,
                checkov_timeout=self._checkov_timeout,
                opa_policy_dir=self._opa_policy_dir,
            ),
            addresses={key: str(value) for key, value in module.addresses.items()},
            source_addresses={
                address: str(component.id)
                for component in graph.components
                for address in component.source_addresses
            },
        )

    # --- ingest --------------------------------------------------------------------------------

    async def ingest(  # noqa: PLR0915 - one linear scan pass
        self, run_id: UUID, plan: ScanPlan, result: SandboxResult
    ) -> None:
        run = await self._runs.get(run_id)
        if run is None or run.status in {RunStatus.PASSED, RunStatus.FAILED, RunStatus.ERROR}:
            return
        steps = await self._steps.list_for_run(run_id)
        now = _now()
        fmt = _step(steps, "fmt")
        fmt_result = _command(result, "fmt")
        fmt_ok = self._apply_fmt(fmt, fmt_result, now)
        if fmt is not None:
            await self._steps.update(fmt)

        source_map = SourceMap.from_plan(plan.addresses, plan.source_addresses)
        versions: dict[str, str] = {"iac": _version_of(result, "iac_version")}
        normalized_by_tool: dict[Tool, NormalizedResult] = {}
        command_results: dict[str, CommandResult | None] = {}
        for tool, step_name, version_command, required in _TOOL_SPECS:
            version = _version_of(result, version_command)
            versions[tool.value] = version
            command = _command(result, step_name)
            if tool is Tool.CHECKOV:
                raw = _command(result, "checkov")
                healthy = (
                    raw is not None and not raw.timed_out and raw.exit_code in _ACCEPTED_EXITS[Tool.CHECKOV]
                )
                filtered = _command(result, "checkov_filter")
                if healthy and filtered is not None and not filtered.timed_out:
                    command = filtered
                command_results["checkov_filter"] = filtered
            command_results[step_name] = command
            configured = any(item.id == step_name for item in plan.commands)
            context = RunContext(
                org_id=run.org_id,
                architecture_id=run.architecture_id,
                version_id=run.version_id,
                run_id=run.id,
                observed_at=now,
                source_version=version,
            )
            normalized = await self._process_tool(
                tool=tool,
                step=_step(steps, step_name),
                result=command,
                context=context,
                source_map=source_map,
                now=now,
                configured=configured,
                required=required,
            )
            if normalized is not None:
                normalized_by_tool[tool] = normalized

        evidence_ids: list[UUID] = []
        for tool, normalized in normalized_by_tool.items():
            evidence_ids.extend(await self._store_findings(run, normalized, now))
            if run.version_id is not None:
                await self._findings.mark_absent_fixed(
                    run.org_id,
                    run.version_id,
                    {finding.fingerprint for finding in normalized.findings},
                    tool=tool,
                )
        await self._store_scan_summary(run, normalized_by_tool, versions, command_results, fmt_result, now)
        await self._store_artifacts(run, normalized_by_tool, command_results)
        await self._store_terminal_log(run, plan, result, normalized_by_tool)
        cost_step = _step(steps, "cost")
        cost_ok = await self._store_cost(run, plan, cost_step, now)

        run.tool_versions = {**versions, "normalizer": NORMALIZER_VERSION}
        run.sandbox_id = result.workspace_id
        run.finished_at = now
        if result.error is not None:
            run.status = RunStatus.ERROR
            run.error = {"code": "OCTO_EV_503_SANDBOX", "message": result.error[:2000]}
        elif (not fmt_ok and run.version_id is not None) or Tool.CHECKOV not in normalized_by_tool:
            # A repository that is not fmt-clean is the customer's style, not a failed scan: the
            # fmt step still shows "failed", but only rendered versions (ours) must be fmt-clean.
            run.status = RunStatus.FAILED
            run.error = {"code": "OCTO_EV_422_SCAN", "message": "a required scan step failed"}
        else:
            run.status = RunStatus.PASSED
            run.error = None
        await self._runs.update(run)
        total_findings = sum(len(item.findings) for item in normalized_by_tool.values())
        await outbox.write(
            self._session,
            _event(
                run,
                "evidence.attached",
                {
                    "runId": public(IdPrefix.RUN, run.id),
                    "versionId": public(IdPrefix.VERSION, run.version_id) if run.version_id else None,
                    "evidenceIds": [public(IdPrefix.EVIDENCE, item) for item in evidence_ids],
                    "findings": total_findings,
                    "costStored": cost_ok,
                },
            ),
        )
        await outbox.write(
            self._session,
            _event(
                run,
                "run.finished",
                {
                    "runId": public(IdPrefix.RUN, run.id),
                    "status": run.status.value,
                    "findings": total_findings,
                },
            ),
        )
        await self._report(run, steps, evidence_ids, cost_step)

    async def _process_tool(  # noqa: PLR0911 - one branch per tool outcome
        self,
        *,
        tool: Tool,
        step: RunStep | None,
        result: CommandResult | None,
        context: RunContext,
        source_map: SourceMap,
        now: datetime,
        configured: bool,
        required: bool,
    ) -> NormalizedResult | None:
        if step is None:
            return None
        if not configured:
            self._skip_step(step, now, f"{tool.value} is not configured")
            await self._steps.update(step)
            return None
        if result is None:
            if required:
                self._fail_step(step, now, "OCTO_EV_422_TOOL_OUTPUT", f"{tool.value} did not run")
            else:
                self._skip_step(step, now, f"{tool.value} did not run")
            await self._steps.update(step)
            return None
        if not required and result.exit_code == TOOL_NOT_FOUND_EXIT:
            self._skip_step(step, now, f"{tool.value} is not installed in the sandbox")
            await self._steps.update(step)
            return None
        if result.timed_out:
            self._fail_step(step, now, "OCTO_EV_422_TIMEOUT", f"{tool.value} timed out")
            await self._steps.update(step)
            return None
        if result.exit_code not in _ACCEPTED_EXITS[tool]:
            self._fail_step(
                step,
                now,
                "OCTO_EV_422_TOOL_OUTPUT",
                (result.stderr or result.stdout or f"{tool.value} failed")[:2000],
            )
            await self._steps.update(step)
            return None
        try:
            normalized = _NORMALIZERS[tool](result.stdout, context=context, source_map=source_map)
        except MalformedToolOutputError as exc:
            # Temporary diagnostic: a short prefix distinguishes "no JSON" from "wrong JSON".
            snippet = (result.stdout or result.stderr or "")[:400].replace("\n", " ")
            self._fail_step(
                step, now, "OCTO_EV_422_TOOL_OUTPUT", f"{exc}: len={len(result.stdout)} {snippet!r}"
            )
            await self._steps.update(step)
            return None
        step.status = StepStatus.PASSED
        step.started_at = step.started_at or now
        step.finished_at = now
        step.duration_ms = result.duration_ms
        step.output = {
            "exitCode": result.exit_code,
            "findings": len(normalized.findings),
            "warnings": list(normalized.warnings),
            "toolVersion": context.source_version,
        }
        await self._steps.update(step)
        return normalized

    @staticmethod
    def _skip_step(step: RunStep, now: datetime, reason: str) -> None:
        step.status = StepStatus.SKIPPED
        step.finished_at = now
        step.output = {"reason": reason}

    # --- failure path --------------------------------------------------------------------------

    async def fail(self, run_id: UUID, code: str, message: str) -> None:
        run = await self._runs.get(run_id)
        if run is None or run.status in {RunStatus.PASSED, RunStatus.FAILED, RunStatus.ERROR}:
            return
        now = _now()
        for step in await self._steps.list_for_run(run_id):
            if step.status in {StepStatus.PENDING, StepStatus.RUNNING}:
                step.status = StepStatus.FAILED if step.name != "cost" else StepStatus.SKIPPED
                step.finished_at = now
                step.output = {"error": {"code": code, "message": message[:2000]}}
                await self._steps.update(step)
        run.status = RunStatus.ERROR
        run.error = {"code": code, "message": message[:2000]}
        run.finished_at = now
        await self._runs.update(run)
        await outbox.write(
            self._session,
            _event(
                run,
                "run.finished",
                {"runId": public(IdPrefix.RUN, run.id), "status": run.status.value},
            ),
        )
        failure = SyncFinish(outcome=SyncOutcome.FAILED, error=dict(run.error or {}))
        await self._sync.finish_by_key(run.org_id, SyncComponent.SCANNERS, f"scanners-{run.id}", failure)
        await self._sync.finish_by_key(
            run.org_id, SyncComponent.COST, f"cost-{run.id}", SyncFinish(outcome=SyncOutcome.SKIPPED)
        )

    async def _report(
        self, run: Run, steps: list[RunStep], evidence_ids: list[UUID], cost_step: RunStep | None
    ) -> None:
        """Close the run's Sync Health attempts: scanners (with tool warnings) and cost."""
        optional = {name for _tool, name, _version, required in _TOOL_SPECS if not required}
        warnings = tuple(
            f"{step.name} {step.status.value}"
            for step in steps
            if step.name in optional and step.status in {StepStatus.SKIPPED, StepStatus.FAILED}
        )
        scanners = (
            SyncFinish(outcome=SyncOutcome.SUCCEEDED, warnings=warnings, evidence_ids=tuple(evidence_ids))
            if run.status == RunStatus.PASSED
            else SyncFinish(outcome=SyncOutcome.FAILED, error=dict(run.error or {}))
        )
        await self._sync.finish_by_key(run.org_id, SyncComponent.SCANNERS, f"scanners-{run.id}", scanners)
        cost_status = cost_step.status if cost_step is not None else StepStatus.SKIPPED
        cost = {
            StepStatus.PASSED: SyncFinish(outcome=SyncOutcome.SUCCEEDED),
            StepStatus.FAILED: SyncFinish(
                outcome=SyncOutcome.FAILED,
                error=(cost_step.output or {}).get("error") if cost_step is not None else None,
            ),
        }.get(cost_status, SyncFinish(outcome=SyncOutcome.SKIPPED))
        await self._sync.finish_by_key(run.org_id, SyncComponent.COST, f"cost-{run.id}", cost)

    # --- section helpers -----------------------------------------------------------------------

    def _apply_fmt(self, step: RunStep | None, result: CommandResult | None, now: datetime) -> bool:
        if step is None or result is None:
            if step is not None:
                step.status = StepStatus.SKIPPED
                step.finished_at = now
            return True
        step.started_at = step.started_at or now
        step.finished_at = now
        step.duration_ms = result.duration_ms
        if result.exit_code == 0:
            step.status = StepStatus.PASSED
            step.output = {"exitCode": 0}
            return True
        step.status = StepStatus.FAILED
        step.output = {
            "exitCode": result.exit_code,
            "message": (result.stdout or result.stderr or "fmt failed")[:2000],
        }
        return False

    @staticmethod
    def _fail_step(
        step: RunStep | None, now: datetime, code: str, message: str, *, skipped: bool = False
    ) -> None:
        if step is None:
            return
        step.status = StepStatus.SKIPPED if skipped else StepStatus.FAILED
        step.finished_at = now
        step.output = {"error": {"code": code, "message": message}}

    async def _store_findings(self, run: Run, normalized: NormalizedResult, now: datetime) -> list[UUID]:
        evidence_ids: list[UUID] = []
        drafts_by_key = {draft.idempotency_key: draft for draft in normalized.evidence}
        for finding_draft in normalized.findings:
            evidence_draft = drafts_by_key.get(finding_draft.evidence_key)
            if evidence_draft is None:  # pragma: no cover - normalizer invariants hold
                continue
            record = Evidence(
                org_id=run.org_id,
                architecture_id=run.architecture_id,
                version_id=run.version_id,
                run_id=run.id,
                type=evidence_draft.type,
                source=evidence_draft.source,
                source_version=evidence_draft.source_version,
                idempotency_key=evidence_draft.idempotency_key,
                payload=evidence_draft.payload,
                observed_at=now,
            )
            stored, inserted = await self._evidence.insert_if_absent(record)
            if inserted:
                await self._targets.insert_many(
                    [
                        EvidenceTarget(
                            evidence_id=stored.id,
                            target_type=target.target_type,
                            target_id=target.target_id,
                            org_id=run.org_id,
                        )
                        for target in evidence_draft.targets
                    ]
                )
            previous = (
                await self._findings.existing_evidence_id(
                    run.org_id, run.version_id, finding_draft.fingerprint
                )
                if run.version_id is not None
                else None
            )
            finding = Finding(
                org_id=run.org_id,
                evidence_id=stored.id,
                architecture_id=run.architecture_id,
                version_id=run.version_id,
                run_id=run.id,
                rule_id=finding_draft.rule_id,
                tool=finding_draft.tool,
                severity=finding_draft.severity,
                component_id=finding_draft.component_id,
                connection_id=finding_draft.connection_id,
                title=finding_draft.title,
                message=finding_draft.message,
                frameworks=list(finding_draft.frameworks),
                file=finding_draft.file,
                line=finding_draft.line,
                fix=None,
                fingerprint=finding_draft.fingerprint,
                status=FindingStatus.OPEN,
                first_seen_at=now,
                last_seen_at=now,
            )
            await self._findings.upsert(finding)
            if previous is not None and previous != stored.id:
                await self._evidence.supersede(previous, stored.id)
            evidence_ids.append(stored.id)
        return evidence_ids

    async def _store_scan_summary(  # noqa: PLR0917 - one parameter per evidence field
        self,
        run: Run,
        normalized: dict[Tool, NormalizedResult],
        versions: dict[str, str],
        commands: dict[str, CommandResult | None],
        fmt: CommandResult | None,
        now: datetime,
    ) -> None:
        checkov_result = normalized.get(Tool.CHECKOV)
        payload: dict[str, Any] = {
            "versionId": str(run.version_id),
            "normalizerVersion": NORMALIZER_VERSION,
            "fmtExitCode": fmt.exit_code if fmt else None,
            "tools": {
                tool.value: {
                    "version": versions.get(tool.value, "unknown"),
                    "stats": result.stats,
                    "warnings": list(result.warnings),
                }
                for tool, result in normalized.items()
            },
            "executions": {
                name: {"exitCode": result.exit_code, "timedOut": result.timed_out}
                for name, result in commands.items()
                if result is not None
            },
            # Kept for readers of the first Checkov-only summary rows.
            "stats": checkov_result.stats if checkov_result else {},
            "warnings": list(checkov_result.warnings) if checkov_result else [],
        }
        source_version = versions.get(Tool.CHECKOV.value, "unknown")
        key = canonical_key({"kind": "scan_summary", "versionId": str(run.version_id), "payload": payload})
        record = Evidence(
            org_id=run.org_id,
            architecture_id=run.architecture_id,
            version_id=run.version_id,
            run_id=run.id,
            type=EvidenceType.SCAN_SUMMARY,
            source="scan",
            source_version=source_version,
            idempotency_key=key,
            payload=payload,
            observed_at=now,
        )
        stored, inserted = await self._evidence.insert_if_absent(record)
        if inserted:
            targets = [
                EvidenceTarget(
                    evidence_id=stored.id,
                    target_type=TargetType.ARCHITECTURE,
                    target_id=run.architecture_id,
                    org_id=run.org_id,
                )
            ]
            if run.version_id is not None:
                targets.append(
                    EvidenceTarget(
                        evidence_id=stored.id,
                        target_type=TargetType.VERSION,
                        target_id=run.version_id,
                        org_id=run.org_id,
                    )
                )
            await self._targets.insert_many(targets)

    async def _store_artifacts(
        self,
        run: Run,
        normalized: dict[Tool, NormalizedResult],
        commands: dict[str, CommandResult | None],
    ) -> None:
        if self._artifacts is None or not normalized:
            return
        existing = {artifact.name: artifact for artifact in run.artifacts}
        for tool in normalized:
            command = commands.get("checkov_filter") if tool is Tool.CHECKOV else commands.get(tool.value)
            if command is None or command.timed_out:
                continue
            try:
                payload = sanitize(tool, command.stdout)
                reference = await self._artifacts.put(f"evidence/runs/{run.id}/{tool.value}.json", payload)
            except Exception:  # noqa: BLE001, S112 - an artifact must never fail the scan
                continue
            existing[f"{tool.value}.json"] = Artifact(
                name=f"{tool.value}.json",
                uri=reference.uri,
                key=reference.key,
                sha256=reference.sha256,
                size_bytes=reference.size_bytes,
            )
        run.artifacts = list(existing.values())

    async def _store_terminal_log(
        self,
        run: Run,
        plan: ScanPlan,
        result: SandboxResult,
        normalized: dict[Tool, NormalizedResult],
    ) -> None:
        """Keep the shell session (redacted) so the scan can be replayed after its sandbox is gone."""
        if self._artifacts is None:
            return
        notes = {
            ("checkov_filter" if tool is Tool.CHECKOV else tool.value): (
                f"{len(item.findings)} finding{'' if len(item.findings) == 1 else 's'}"
            )
            for tool, item in normalized.items()
        }
        try:
            payload = terminal_log(plan.commands, result.commands, notes=notes, error=result.error)
            reference = await self._artifacts.put(
                f"evidence/runs/{run.id}/{TERMINAL_LOG_NAME}",
                payload,
                content_type="text/plain; charset=utf-8",
            )
        except Exception:  # noqa: BLE001 - an artifact must never fail the scan
            return
        artifacts = [item for item in run.artifacts if item.name != TERMINAL_LOG_NAME]
        artifacts.append(
            Artifact(
                name=TERMINAL_LOG_NAME,
                uri=reference.uri,
                key=reference.key,
                sha256=reference.sha256,
                size_bytes=reference.size_bytes,
            )
        )
        run.artifacts = artifacts

    async def _store_cost(self, run: Run, plan: ScanPlan, step: RunStep | None, now: datetime) -> bool:
        if step is None or run.version_id is None:
            return False
        step.started_at = step.started_at or now
        try:
            graph = await self._versions.snapshot(run.org_id, run.architecture_id, run.version_id)
            if graph is None:
                self._fail_step(step, now, "OCTO_EV_404_NOT_FOUND", "version not found", skipped=True)
                return False
            scope = await self._architectures.scope(run.org_id, run.architecture_id)
            if scope is None:
                self._fail_step(step, now, "OCTO_EV_404_NOT_FOUND", "architecture not found", skipped=True)
                return False
            priced = await self._pricer.estimate(graph, provider=scope.provider, region=scope.region)
            key = canonical_key(
                {
                    "kind": "cost",
                    "graphHash": graph.graph_hash,
                    "priceBook": priced.price_book_version,
                    "profile": priced.profile,
                    "region": priced.region,
                    "provider": scope.provider.value,
                }
            )
            previous = await self._evidence.latest_for_version(
                run.org_id, run.architecture_id, run.version_id, EvidenceType.COST
            )
            record = Evidence(
                org_id=run.org_id,
                architecture_id=run.architecture_id,
                version_id=run.version_id,
                run_id=run.id,
                type=EvidenceType.COST,
                source="cost",
                source_version=priced.price_book_version,
                idempotency_key=key,
                payload={
                    "totalCents": (sum(line.monthly_micros for line in priced.lines) + 5_000) // 10_000,
                    "currency": priced.currency,
                    "priceBook": priced.price_book_version,
                    "profile": priced.profile,
                },
                observed_at=now,
            )
            stored, inserted = await self._evidence.insert_if_absent(record)
            if inserted:
                await self._targets.insert_many(
                    [
                        EvidenceTarget(
                            evidence_id=stored.id,
                            target_type=TargetType.ARCHITECTURE,
                            target_id=run.architecture_id,
                            org_id=run.org_id,
                        ),
                        EvidenceTarget(
                            evidence_id=stored.id,
                            target_type=TargetType.VERSION,
                            target_id=run.version_id,
                            org_id=run.org_id,
                        ),
                    ]
                )
                estimate, lines = build_cost_snapshot(
                    priced,
                    graph,
                    org_id=run.org_id,
                    architecture_id=run.architecture_id,
                    version_id=run.version_id,
                    run_id=run.id,
                    evidence_id=stored.id,
                )
                await self._costs.insert(estimate, lines)
                if previous is not None and previous.id != stored.id:
                    await self._evidence.supersede(previous.id, stored.id)
            existing = await self._costs.get_by_evidence(stored.id)
            if existing is None:
                # A previous attempt stored the evidence row but rolled back before its estimate
                # (or the estimate write failed). Complete it now from the same priced input.
                estimate, lines = build_cost_snapshot(
                    priced,
                    graph,
                    org_id=run.org_id,
                    architecture_id=run.architecture_id,
                    version_id=run.version_id,
                    run_id=run.id,
                    evidence_id=stored.id,
                )
                await self._costs.insert(estimate, lines)
                existing = estimate
            step.status = StepStatus.PASSED
            step.finished_at = now
            step.duration_ms = 0
            step.output = {
                "totalCents": existing.total_cents if existing is not None else None,
                "lines": len(await self._costs.lines_for(existing.id)) if existing is not None else 0,
            }
            await self._steps.update(step)
            return True
        except Exception as exc:  # noqa: BLE001 - cost is best-effort; findings must survive
            self._fail_step(step, now, "OCTO_EV_422_COST", f"{exc.__class__.__name__}: {exc}")
            await self._steps.update(step)
            return False


def plan_version(run: Run) -> UUID:
    """The pipeline only starts runs with a version; this keeps mypy honest and fails loudly."""
    if run.version_id is None:
        raise RunNotRunnableError("run has no version")
    return run.version_id


def _event(run: Run, event_type: str, payload: dict[str, Any]) -> OutboxEvent:
    return OutboxEvent(
        org_id=run.org_id,
        event_type=event_type,
        aggregate_type="architecture",
        aggregate_id=run.architecture_id,
        architecture_id=run.architecture_id,
        payload=payload,
        occurred_at=utcnow(),
    )


__all__ = [
    "CHECKOV_TIMEOUT_SECONDS",
    "FMT_TIMEOUT_SECONDS",
    "STEPS",
    "RunNotRunnableError",
    "ScanPipeline",
    "build_commands",
]
