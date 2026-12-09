"""Source scans: run the toolchain on repository files (a Git sync) instead of a rendered version.

One sandbox pass does both jobs the repo sync needs:

1. the scanners (fmt, Checkov, Trivy, TFLint, OPA) on the repository's own HCL, normalized and
   stored as evidence exactly like a version scan, but with ``version_id = null`` (target =
   architecture) and run trigger ``repo-sync``;
2. optionally a **credential-free plan**: ``init -backend=false``, ``plan -refresh=false``,
   ``show -json``. The AWS provider gets static *mock* keys and ``skip_*`` flags from an override
   file written by the sandbox itself **after** the scanners ran, so scanners never see it. No real
   credential is ever involved, and ``AWS_*`` variables stay forbidden by the sandbox.

The plan JSON is returned to the caller (the git integration hands it to the Terraform importer,
which sanitizes it). It is never stored here.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.core.ids import IdPrefix, encode
from app.modules.evidence.application.plan_inputs import PLAN_INPUTS_FILE, missing_plan_inputs
from app.modules.evidence.application.scan import STEPS, ScanPipeline, build_commands
from app.modules.evidence.domain.entities import Run, RunStep
from app.modules.evidence.domain.value_objects import PlanSummary, RunKind, RunStatus, StepStatus
from app.modules.evidence.ports.inbound import SourceScanOutcome, SourceScanRequest
from app.modules.evidence.ports.outbound import CommandResult, SandboxCommand, SandboxRunner, ScanPlan
from app.shared.clock import utcnow

SOURCE_TRIGGER = "repo-sync"  # the default ``SourceScanRequest.trigger``
OVERRIDE_FILE = "zz_octopoda_override.tf"
PLAN_TIMEOUT_SECONDS = 300
MAX_FILES = 500
MAX_BYTES = 5 * 1024 * 1024

#: Mock credentials for an offline plan. Static, fake and public: they authenticate to nothing.
_OVERRIDE = """provider "aws" {
  access_key                  = "octopoda-mock"
  secret_key                  = "octopoda-mock"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
}
"""
_WRITE_OVERRIDE = f"open({OVERRIDE_FILE!r}, 'w').write({_OVERRIDE!r})"

PipelineFactory = Callable[[AsyncSession], ScanPipeline]
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class SourceScanError(ValueError):
    """The request itself is unusable (too many files, unsafe path)."""


def plan_commands(*, iac: str, plugin_dir: str | None) -> tuple[SandboxCommand, ...]:
    init = [iac, "init", "-backend=false", "-input=false", "-no-color"]
    if plugin_dir:
        init.append(f"-plugin-dir={plugin_dir}")
    return (
        override_command(),
        SandboxCommand(id="plan_init", argv=tuple(init), timeout_seconds=PLAN_TIMEOUT_SECONDS),
        SandboxCommand(
            id="plan_plan",
            argv=(iac, "plan", "-refresh=false", "-lock=false", "-input=false", "-no-color", "-out=tfplan"),
            timeout_seconds=PLAN_TIMEOUT_SECONDS,
        ),
        SandboxCommand(id="plan_show", argv=(iac, "show", "-json", "tfplan"), timeout_seconds=120),
    )


def override_command() -> SandboxCommand:
    """Write the mock-credential provider override (after fmt/scanners ran, before ``plan``)."""
    return SandboxCommand(id="plan_override", argv=("python", "-c", _WRITE_OVERRIDE), timeout_seconds=30)


def check_files(files: dict[str, str]) -> None:
    if not files:
        raise SourceScanError("the repository has no Terraform files")
    if len(files) > MAX_FILES:
        raise SourceScanError(f"too many files ({len(files)} > {MAX_FILES})")
    size = sum(len(content.encode("utf-8")) for content in files.values())
    if size > MAX_BYTES:
        raise SourceScanError(f"repository files exceed {MAX_BYTES} bytes")
    for path in files:
        if path.startswith("/") or ".." in path.split("/") or path == OVERRIDE_FILE:
            raise SourceScanError(f"unsafe path {path!r}")


class SourceScanner:
    def __init__(
        self,
        *,
        pipeline: PipelineFactory,
        sandbox: SandboxRunner,
        backend: str,
        plugin_dir: str | None,
        fmt_timeout: int = 60,
        checkov_timeout: int = 300,
        opa_policy_dir: str | None = None,
        sessions: SessionFactory = session_scope,
    ) -> None:
        self._pipeline = pipeline
        self._sandbox = sandbox
        self._backend = backend
        # Only meaningful locally: remote images ship an offline mirror, and a host path does not
        # exist there (`-plugin-dir` made `tofu init` fail with "cannot search").
        self._plugin_dir = plugin_dir if backend == "local" else None
        self._fmt_timeout = fmt_timeout
        self._checkov_timeout = checkov_timeout
        self._opa_policy_dir = opa_policy_dir
        self._sessions = sessions

    async def scan(self, request: SourceScanRequest) -> SourceScanOutcome:
        check_files(request.files)
        async with self._sessions() as session:
            run = await self._create_run(session, request)
            await session.commit()
        plan = self._plan(run, request)
        result = await self._sandbox.run(plan)
        async with self._sessions() as session:
            pipeline = self._pipeline(session)
            await pipeline.ingest(run.id, plan, result)
            outcome = await self._outcome(session, pipeline, run.id, request, result.command)
            await session.commit()
        return outcome

    # -- steps ------------------------------------------------------------------------------------

    async def _create_run(self, session: AsyncSession, request: SourceScanRequest) -> Run:
        pipeline = self._pipeline(session)
        now = utcnow()
        run = Run(
            org_id=request.org_id,
            architecture_id=request.architecture_id,
            version_id=None,
            kind=RunKind.SCAN,
            trigger=request.trigger,
            status=RunStatus.RUNNING,
            requested_by=request.requested_by,
            tool_versions={},
            artifacts=[],
            started_at=now,
        )
        await pipeline.runs.insert(run)
        steps = await pipeline.steps.ensure(
            [
                RunStep(org_id=run.org_id, run_id=run.id, name=name, status=StepStatus.PENDING, attempt=1)
                for name in STEPS
            ]
        )
        for step in steps:
            if step.name in {"render", "cost"}:
                step.status = StepStatus.SKIPPED
                step.started_at = step.finished_at = now
                outputs: dict[str, dict[str, Any]] = {
                    "render": {"source": "repository", "files": len(request.files)},
                    "cost": {"reason": "repository scans are priced through the import proposal"},
                }
                step.output = outputs[step.name]
                await pipeline.steps.update(step)
        return run

    def _plan(self, run: Run, request: SourceScanRequest) -> ScanPlan:
        commands = list(
            build_commands(
                backend=self._backend,
                fmt_timeout=self._fmt_timeout,
                checkov_timeout=self._checkov_timeout,
                opa_policy_dir=self._opa_policy_dir,
            )
        )
        files = dict(request.files)
        if request.include_plan:
            iac = next((c.argv[0] for c in commands if c.id == "fmt"), "terraform")
            commands.extend(plan_commands(iac=iac, plugin_dir=self._plugin_dir))
            # Required variables nothing assigns get placeholders, so the credential-free plan
            # runs (an exported module, or a repository that keeps its tfvars out of git).
            inputs = missing_plan_inputs(files)
            if inputs:
                files[PLAN_INPUTS_FILE] = json.dumps(inputs, indent=2, sort_keys=True) + "\n"
        return ScanPlan(
            run_id=str(run.id),
            workspace_id=encode(IdPrefix.WORKSPACE, run.id),
            org_id=encode(IdPrefix.ORGANIZATION, run.org_id),
            architecture_id=encode(IdPrefix.ARCHITECTURE, run.architecture_id),
            project_id=encode(IdPrefix.PROJECT, request.project_id),
            version_id="",
            graph_revision=0,
            observed_at=utcnow().isoformat(),
            sandbox_backend=self._backend,
            files=files,
            commands=tuple(commands),
            addresses={},
            source_addresses=dict(request.source_addresses),
            # A remote plan needs the image with the offline provider mirror (workbench extends
            # scanner); locally the host's own plugin cache is used.
            image_key="workbench" if request.include_plan and self._backend != "local" else "scanner",
        )

    async def _outcome(
        self,
        session: AsyncSession,
        pipeline: ScanPipeline,
        run_id: UUID,
        request: SourceScanRequest,
        command: Callable[[str], CommandResult | None],
    ) -> SourceScanOutcome:
        run = await pipeline.runs.get(run_id)
        assert run is not None  # noqa: S101 - created above in this very scan
        findings = await pipeline.findings.for_run(run.org_id, run.id, limit=500)
        summary: dict[str, int] = {}
        for finding in findings:
            summary[finding.severity.value] = summary.get(finding.severity.value, 0) + 1
        summary["total"] = len(findings)
        summary["mapped"] = sum(1 for finding in findings if finding.component_id is not None)
        top = tuple(
            {
                "ruleId": f.rule_id,
                "tool": f.tool.value,
                "severity": f.severity.value,
                "title": f.title,
                "file": f.file,
                "line": f.line,
                "componentId": str(f.component_id) if f.component_id else None,
            }
            for f in findings[:10]
        )
        plan_json, plan_error, plan_summary = (None, None, None)
        if request.include_plan:
            plan_json, plan_error = _read_plan(command)
            if plan_json is not None:
                plan_summary = _plan_counts(plan_json)
                run.plan_summary = PlanSummary(**plan_summary)
                await pipeline.runs.update(run)
        return SourceScanOutcome(
            run_id=run.id,
            status=run.status.value,
            summary=summary,
            plan=plan_json,
            plan_error=plan_error,
            plan_summary=plan_summary,
            top_findings=top,
            error=run.error,
        )


def _read_plan(
    command: Callable[[str], CommandResult | None],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    for step in ("plan_override", "plan_init", "plan_plan"):
        result = command(step)
        if result is None:
            return None, {"step": step, "message": "the plan step did not run"}
        if result.timed_out or result.exit_code != 0:
            return None, {
                "step": step,
                "exitCode": result.exit_code,
                "timedOut": result.timed_out,
                "message": _tail(result.stderr or result.stdout),
            }
    show = command("plan_show")
    if show is None or show.exit_code != 0:
        return None, {"step": "plan_show", "message": _tail(show.stderr if show else "show did not run")}
    try:
        document = json.loads(show.stdout)
    except ValueError:
        return None, {
            "step": "plan_show",
            "message": "terraform show did not return JSON (output truncated?)",
        }
    if not isinstance(document, dict) or "resource_changes" not in document:
        return None, {"step": "plan_show", "message": "not a Terraform plan document"}
    return document, None


def _plan_counts(document: dict[str, Any]) -> dict[str, int]:
    counts = {"add": 0, "change": 0, "destroy": 0}
    for change in document.get("resource_changes") or []:
        actions = set((change.get("change") or {}).get("actions") or [])
        if "create" in actions:
            counts["add"] += 1
        if "update" in actions:
            counts["change"] += 1
        if "delete" in actions:
            counts["destroy"] += 1
    return counts


def _tail(text: str, limit: int = 1500) -> str:
    """The last lines of a tool's output: Terraform puts the error at the end."""
    text = (text or "").strip()
    return text[-limit:]


__all__ = [
    "OVERRIDE_FILE",
    "SOURCE_TRIGGER",
    "SourceScanError",
    "SourceScanOutcome",
    "SourceScanRequest",
    "SourceScanner",
    "check_files",
    "plan_commands",
]
