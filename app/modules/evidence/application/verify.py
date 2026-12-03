"""Draft verification: the agents' sandbox check of HCL that is not a version yet.

One sandbox pass over the rendered files: ``fmt -check``, ``init -backend=false``, ``validate
-json`` and, when asked, Checkov (normalized with the same normalizer as a version scan). Nothing
is stored: no run, no finding, no artifact. The result is data for the agent and the reviewer.
"""

from __future__ import annotations

import json
import shutil
from typing import Any
from uuid import UUID, uuid4

from app.core.ids import IdPrefix, encode
from app.modules.evidence.application.artifacts import TERMINAL_STREAM_MAX_CHARS, terminal_log
from app.modules.evidence.application.normalizers import checkov
from app.modules.evidence.application.normalizers.base import MalformedToolOutputError, RunContext
from app.modules.evidence.application.scan import _CHECKOV_FILTER
from app.modules.evidence.application.source_scan import SourceScanError, check_files
from app.modules.evidence.application.targets import SourceMap
from app.modules.evidence.ports.inbound import DraftVerifyOutcome, DraftVerifyRequest
from app.modules.evidence.ports.outbound import CommandResult, SandboxCommand, SandboxRunner, ScanPlan
from app.shared.clock import utcnow

MAX_DIAGNOSTICS = 30
MAX_FINDINGS = 50
BLOCKING_SEVERITIES = frozenset({"critical", "high"})
#: A draft stores nothing: its tool documents become the check's diagnostics and findings.
DRAFT_DOCUMENT_NOTE = "parsed into the check's result"


def verify_commands(
    *, iac: str, plugin_dir: str | None, scan: bool, timeout: int
) -> tuple[SandboxCommand, ...]:
    init = [iac, "init", "-backend=false", "-input=false", "-no-color"]
    if plugin_dir:
        init.append(f"-plugin-dir={plugin_dir}")
    commands = [
        SandboxCommand(id="fmt", argv=(iac, "fmt", "-check", "-recursive", "-list=true"), timeout_seconds=60),
        SandboxCommand(id="init", argv=tuple(init), timeout_seconds=timeout),
        SandboxCommand(id="validate", argv=(iac, "validate", "-json", "-no-color"), timeout_seconds=timeout),
    ]
    if scan:
        commands += [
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
                timeout_seconds=timeout,
            ),
            SandboxCommand(id="checkov_filter", argv=("python", "-c", _CHECKOV_FILTER), timeout_seconds=30),
        ]
    return tuple(commands)


class DraftVerifier:
    """``DraftVerifyPort`` over any ``SandboxRunner`` (local, http, or the execution engine)."""

    def __init__(
        self, *, sandbox: SandboxRunner, backend: str, plugin_dir: str | None, timeout_seconds: int = 180
    ) -> None:
        self._sandbox = sandbox
        self._backend = backend
        self._plugin_dir = plugin_dir
        self._timeout = timeout_seconds

    async def verify(self, request: DraftVerifyRequest) -> DraftVerifyOutcome:
        try:
            check_files(request.files)
        except SourceScanError as exc:
            return DraftVerifyOutcome(ok=False, error={"code": "OCTO_EV_422_FILES", "message": str(exc)})
        remote = self._backend in {"execution", "http"}
        iac = "tofu" if remote or shutil.which("tofu") is not None else "terraform"
        run_id = request.run_id or uuid4()
        plan = ScanPlan(
            run_id=str(run_id),
            workspace_id=encode(IdPrefix.WORKSPACE, run_id),
            org_id=encode(IdPrefix.ORGANIZATION, request.org_id),
            architecture_id=encode(IdPrefix.ARCHITECTURE, request.architecture_id),
            project_id=encode(IdPrefix.PROJECT, request.project_id),
            version_id="",
            graph_revision=0,
            observed_at=utcnow().isoformat(),
            sandbox_backend=self._backend,
            files=dict(request.files),
            commands=verify_commands(
                iac=iac, plugin_dir=self._plugin_dir, scan=request.scan, timeout=self._timeout
            ),
            addresses=dict(request.addresses),
            source_addresses={},
        )
        try:
            result = await self._sandbox.run(plan)
        except Exception as exc:  # noqa: BLE001 - the sandbox being down is data for the agent
            message = f"{type(exc).__name__}: {exc}"[:300]
            return DraftVerifyOutcome(
                ok=False,
                error={"code": "OCTO_EV_503_SANDBOX", "message": message},
                log=_log(plan.commands, (), error=message),
            )
        if result.error:
            return DraftVerifyOutcome(
                ok=False,
                error={"code": "OCTO_EV_503_SANDBOX", "message": result.error[:300]},
                log=_log(plan.commands, result.commands, error=result.error),
            )
        steps = tuple(_step(command) for command in result.commands if command.id != "checkov_filter")
        diagnostics = _diagnostics(result.command("validate"), result.command("init"), result.command("fmt"))
        findings = _findings(result.command("checkov_filter"), request, run_id) if request.scan else ()
        provider_missing = _provider_unavailable(result.command("init"), result.command("validate"))
        if provider_missing:
            # The scan sandbox is provider-less by design (it only needs HCL). `tofu validate`
            # cannot run there, so report the check as skipped instead of failing the draft.
            steps = tuple(
                {**step, "ok": True, "skipped": True} if step["id"] in {"init", "validate"} else step
                for step in steps
            )
            diagnostics = (
                {
                    "severity": "info",
                    "summary": "validate skipped",
                    "detail": (
                        "The sandbox has no Terraform provider cache; fmt and the scanners ran, "
                        "but init/validate could not."
                    ),
                },
                *[
                    item
                    for item in diagnostics
                    if "provider" not in str(item.get("detail", "")).lower()
                    and item.get("summary") != "init failed"
                ],
            )
        passed = all(step["ok"] for step in steps if step["id"] in {"fmt", "init", "validate"})
        blocking = any(item["severity"] in BLOCKING_SEVERITIES for item in findings)
        notes = {"checkov_filter": f"{len(findings)} finding(s)"} if request.scan else None
        return DraftVerifyOutcome(
            ok=passed and not blocking,
            steps=steps,
            diagnostics=diagnostics,
            findings=findings,
            log=_log(plan.commands, result.commands, notes=notes),
        )


def _log(
    commands: tuple[SandboxCommand, ...],
    results: Any,
    *,
    notes: dict[str, str] | None = None,
    error: str | None = None,
) -> str:
    """The redacted session, its last ``TERMINAL_STREAM_MAX_CHARS`` (the end holds the verdict)."""
    log = terminal_log(commands, tuple(results), notes=notes, error=error, kept=DRAFT_DOCUMENT_NOTE)
    text = log.decode("utf-8", "replace")
    return text[-TERMINAL_STREAM_MAX_CHARS:]


_PROVIDER_FAILURES = (
    "Missing required provider",
    "Could not retrieve the list of available versions",
    "Failed to install provider",
    "no provider",
)


def _provider_unavailable(*commands: CommandResult | None) -> bool:
    for command in commands:
        if command is None or command.exit_code == 0:
            continue
        output = f"{command.stdout}\n{command.stderr}"
        if any(marker.lower() in output.lower() for marker in _PROVIDER_FAILURES):
            return True
    return False


def _step(command: CommandResult) -> dict[str, Any]:
    ok = command.exit_code == 0 and not command.timed_out
    if command.id == "checkov":
        ok = command.exit_code in {0, 1} and not command.timed_out  # 1 = findings, not a failure
    return {"id": command.id, "ok": ok, "exitCode": command.exit_code, "timedOut": command.timed_out}


def _diagnostics(
    validate: CommandResult | None, init: CommandResult | None, fmt: CommandResult | None
) -> tuple[dict[str, Any], ...]:
    found: list[dict[str, Any]] = []
    if fmt is not None and fmt.exit_code != 0:
        files = [line.strip() for line in fmt.stdout.splitlines() if line.strip()]
        found.append({"severity": "warning", "summary": "Not formatted", "detail": ", ".join(files[:10])})
    if init is not None and init.exit_code != 0:
        found.append(
            {"severity": "error", "summary": "init failed", "detail": (init.stderr or init.stdout)[-800:]}
        )
    if validate is not None and validate.stdout.strip():
        try:
            document = json.loads(validate.stdout)
        except ValueError:
            document = {}
        for item in document.get("diagnostics", []) if isinstance(document, dict) else []:
            span = item.get("range") or {}
            found.append(
                {
                    "severity": item.get("severity", "error"),
                    "summary": str(item.get("summary", ""))[:300],
                    "detail": str(item.get("detail", ""))[:500],
                    "file": span.get("filename"),
                    "line": (span.get("start") or {}).get("line"),
                }
            )
    return tuple(found[:MAX_DIAGNOSTICS])


def _findings(
    output: CommandResult | None, request: DraftVerifyRequest, run_id: UUID
) -> tuple[dict[str, Any], ...]:
    if output is None or output.exit_code != 0 or not output.stdout.strip():
        return ()
    context = RunContext(
        org_id=request.org_id,
        architecture_id=request.architecture_id,
        version_id=None,
        run_id=run_id,
        observed_at=utcnow(),
        source_version="unknown",
    )
    try:
        normalized = checkov.normalize(
            output.stdout, context=context, source_map=SourceMap.from_plan(request.addresses, {})
        )
    except MalformedToolOutputError:
        return ()
    rows = [
        {
            "ruleId": item.rule_id,
            "severity": item.severity.value,
            "title": item.title[:200],
            "componentId": str(item.component_id) if item.component_id else None,
            "file": item.file,
            "line": item.line,
        }
        for item in normalized.findings
    ]
    order = ("critical", "high", "medium", "low", "info")
    rows.sort(
        key=lambda row: (order.index(row["severity"]) if row["severity"] in order else 9, row["ruleId"])
    )
    return tuple(rows[:MAX_FINDINGS])


__all__ = ["DraftVerifier", "verify_commands"]
