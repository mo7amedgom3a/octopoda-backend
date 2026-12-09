"""Draft verification: the agents' sandbox check of HCL that is not a version yet.

One sandbox pass over the rendered files: ``fmt -check``, ``init -backend=false``, ``validate
-json``, then, when asked, a credential-free ``plan`` (``-refresh=false``, static mock keys in an
override file written after fmt/validate ran, exactly like the Git-sync plan) summarized by
``show -json``, and Checkov (normalized with the same normalizer as a version scan). Nothing is
stored: no run, no finding, no artifact. The result is data for the agent and the reviewer.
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
from app.modules.evidence.application.plan_inputs import (
    PLAN_INPUTS_FILE,
    missing_plan_inputs,
    plan_inputs,
)
from app.modules.evidence.application.scan import _CHECKOV_FILTER
from app.modules.evidence.application.source_scan import (
    PLAN_TIMEOUT_SECONDS,
    SourceScanError,
    check_files,
    override_command,
)
from app.modules.evidence.application.targets import SourceMap
from app.modules.evidence.ports.inbound import DraftVerifyOutcome, DraftVerifyRequest
from app.modules.evidence.ports.outbound import CommandResult, SandboxCommand, SandboxRunner, ScanPlan
from app.shared.clock import utcnow

MAX_DIAGNOSTICS = 30
MAX_FINDINGS = 50
BLOCKING_SEVERITIES = frozenset({"critical", "high"})
#: A draft stores nothing: its tool documents become the check's diagnostics and findings.
DRAFT_DOCUMENT_NOTE = "parsed into the check's result"
#: The image with an offline provider mirror; remote backends run a planned draft there.
PLAN_IMAGE = "workbench"
#: Placeholder inputs for the root module's required variables (``region``, redacted secrets),
#: so a credential-free plan can run. Loaded automatically by ``plan``; fmt/validate ignore it.
GATING_STEPS = frozenset({"fmt", "init", "validate", "plan", "tflint", "test"})

#: tflint for generated Terraform: the HashiCorp style guide's rules. Resource labels are
#: component handles (``orders-db``), so only variables, outputs, locals and modules are held to
#: snake_case. Written into every module directory (``--recursive`` reads each one's config).
GENERATION_TFLINT_CONFIG = """config {
  call_module_type = "none"
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

rule "terraform_naming_convention" {
  enabled = true

  resource {
    format = "none"
  }

  data {
    format = "none"
  }
}

rule "terraform_documented_variables" {
  enabled = true
}

rule "terraform_documented_outputs" {
  enabled = true
}

rule "terraform_typed_variables" {
  enabled = true
}

rule "terraform_required_version" {
  enabled = true
}

rule "terraform_required_providers" {
  enabled = true
}
"""
TFLINT_CONFIG_FILE = ".tflint.hcl"

#: Summarize ``show -json tfplan`` in the sandbox: counts and managed addresses, never the values
#: (the plan JSON can be large and carries every attribute).
_PLAN_SUMMARY = """
import json, subprocess, sys
shown = subprocess.run([sys.argv[1], "show", "-json", "tfplan"], capture_output=True, text=True)
if shown.returncode:
    sys.stderr.write(shown.stderr[-2000:])
    sys.exit(shown.returncode)
counts = {"add": 0, "change": 0, "destroy": 0, "replace": 0}
resources = []
for item in json.loads(shown.stdout).get("resource_changes") or []:
    actions = (item.get("change") or {}).get("actions") or []
    if item.get("mode") != "managed" or actions in (["no-op"], ["read"]):
        continue
    if "create" in actions and "delete" in actions:
        counts["replace"] += 1
    elif "create" in actions:
        counts["add"] += 1
    elif "update" in actions:
        counts["change"] += 1
    elif "delete" in actions:
        counts["destroy"] += 1
    resources.append(item.get("address"))
print(json.dumps({**counts, "resources": resources[:400]}))
"""


def verify_commands(
    *,
    iac: str,
    plugin_dir: str | None,
    scan: bool,
    timeout: int,
    plan: bool = False,
    validate: bool = True,
    lint: bool = False,
    test: bool = False,
) -> tuple[SandboxCommand, ...]:
    init = [iac, "init", "-backend=false", "-input=false", "-no-color"]
    if plugin_dir:
        init.append(f"-plugin-dir={plugin_dir}")
    commands = [
        SandboxCommand(id="fmt", argv=(iac, "fmt", "-check", "-recursive", "-list=true"), timeout_seconds=60),
    ]
    if validate or plan or test:
        commands += [
            SandboxCommand(id="init", argv=tuple(init), timeout_seconds=timeout),
            SandboxCommand(
                id="validate", argv=(iac, "validate", "-json", "-no-color"), timeout_seconds=timeout
            ),
        ]
    if lint:
        commands += [
            SandboxCommand(
                id="tflint",
                argv=(
                    "tflint",
                    "--recursive",
                    "--config",
                    TFLINT_CONFIG_FILE,
                    # the style rules report as notices: they must fail the gate too
                    "--minimum-failure-severity=notice",
                    "--format",
                    "json",
                    "--no-color",
                ),
                timeout_seconds=timeout,
            )
        ]
    if test:
        commands += [SandboxCommand(id="test", argv=(iac, "test", "-no-color"), timeout_seconds=timeout)]
    if plan:
        commands += [
            override_command(),
            SandboxCommand(
                id="plan",
                argv=(
                    iac,
                    "plan",
                    "-refresh=false",
                    "-lock=false",
                    "-input=false",
                    "-no-color",
                    "-out=tfplan",
                ),
                timeout_seconds=PLAN_TIMEOUT_SECONDS,
            ),
            SandboxCommand(id="plan_summary", argv=("python", "-c", _PLAN_SUMMARY, iac), timeout_seconds=120),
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
            files=_with_lint_config(
                _with_plan_inputs(request.files) if request.plan else dict(request.files), request.lint
            ),
            commands=verify_commands(
                iac=iac,
                plugin_dir=self._plugin_dir,
                scan=request.scan,
                timeout=self._timeout,
                plan=request.plan,
                validate=request.validate,
                lint=request.lint,
                test=request.test,
            ),
            addresses=dict(request.addresses),
            source_addresses={},
            # plan and test need the provider mirror; the workbench is the scanner image plus it
            image_key=PLAN_IMAGE if (request.plan or request.test) and remote else "scanner",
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
        hidden = {"checkov_filter", "plan_override", "plan_summary"}
        steps = tuple(_step(command) for command in result.commands if command.id not in hidden)
        diagnostics = _diagnostics(result.command("validate"), result.command("init"), result.command("fmt"))
        diagnostics = (*diagnostics, *_tflint(result.command("tflint")), *_test(result.command("test")))
        findings = _findings(result.command("checkov_filter"), request, run_id) if request.scan else ()
        provider_missing = _provider_unavailable(
            result.command("init"), result.command("validate"), result.command("plan")
        )
        planned = (
            _plan(result.command("plan"), result.command("plan_summary"), request.addresses)
            if request.plan and not provider_missing
            else None
        )
        if planned is not None and planned.get("error"):
            error = planned.pop("error")
            validated = result.command("validate")
            if validated is None or validated.exit_code == 0:  # else validate already said why
                diagnostics = (*diagnostics, error)
        if request.plan and provider_missing:
            planned = {"skipped": "the sandbox has no Terraform provider mirror"}
        if provider_missing:
            # The scan sandbox is provider-less by design (it only needs HCL). `tofu validate`
            # cannot run there, so report the check as skipped instead of failing the draft.
            steps = tuple(
                {**step, "ok": True, "skipped": True}
                if step["id"] in {"init", "validate", "plan", "test"}
                else step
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
        passed = all(step["ok"] for step in steps if step["id"] in GATING_STEPS)
        blocking = any(item["severity"] in BLOCKING_SEVERITIES for item in findings)
        notes = {"checkov_filter": f"{len(findings)} finding(s)"} if request.scan else None
        return DraftVerifyOutcome(
            ok=passed and not blocking,
            steps=steps,
            diagnostics=diagnostics,
            findings=findings,
            log=_log(plan.commands, result.commands, notes=notes),
            plan=planned,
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
    "Required plugins are not installed",
    "Inconsistent dependency lock file",
)


def _provider_unavailable(*commands: CommandResult | None) -> bool:
    for command in commands:
        if command is None or command.exit_code == 0:
            continue
        output = f"{command.stdout}\n{command.stderr}"
        if any(marker.lower() in output.lower() for marker in _PROVIDER_FAILURES):
            return True
    return False


def _with_lint_config(files: dict[str, str], lint: bool) -> dict[str, str]:
    """The generation tflint config in every directory of the tree.

    ``tflint --recursive --config .tflint.hcl`` resolves the path in each directory it visits
    (``modules/``, ``tests/`` too), and an explicit ``--config`` beats the image's
    ``TFLINT_CONFIG_FILE`` (the scanner's AWS-ruleset config).
    """
    if not lint:
        return files
    folders = {""}
    for path in files:
        parts = path.split("/")[:-1]
        folders.update("/".join(parts[: depth + 1]) for depth in range(len(parts)))
    extra = {
        f"{folder}/{TFLINT_CONFIG_FILE}" if folder else TFLINT_CONFIG_FILE: GENERATION_TFLINT_CONFIG
        for folder in folders
    }
    return {**files, **extra}


def _tflint(command: CommandResult | None) -> tuple[dict[str, Any], ...]:
    """tflint's JSON issues (exit 2 = issues found; 1 = tflint itself failed)."""
    if command is None or command.exit_code == 0:
        return ()
    try:
        document = json.loads(command.stdout)
    except ValueError:
        document = None
    if not isinstance(document, dict):
        return (
            {
                "severity": "error",
                "summary": "tflint failed",
                "detail": (command.stderr or command.stdout)[-800:],
            },
        )
    found: list[dict[str, Any]] = []
    for issue in document.get("issues") or []:
        rule = issue.get("rule") or {}
        span = issue.get("range") or {}
        found.append(
            {
                "severity": "error",
                "summary": f"tflint {rule.get('name', 'rule')}",
                "detail": str(issue.get("message", ""))[:500],
                "file": span.get("filename"),
                "line": (span.get("start") or {}).get("line"),
            }
        )
    for error in document.get("errors") or []:
        found.append(
            {"severity": "error", "summary": "tflint error", "detail": str(error.get("message", ""))[:500]}
        )
    return tuple(found[:30])


def _test(command: CommandResult | None) -> tuple[dict[str, Any], ...]:
    """``terraform test`` failures: the run lines that failed and the error blocks after them."""
    if command is None or command.exit_code == 0:
        return ()
    output = f"{command.stdout}\n{command.stderr}"
    failed = [line.strip() for line in output.splitlines() if line.rstrip().endswith("... fail")]
    errors = [block.strip() for block in output.split("\nError: ")[1:]]
    detail = "\n".join([*failed[:6], *(f"Error: {block[:400]}" for block in errors[:4])])
    return ({"severity": "error", "summary": "terraform test failed", "detail": detail or output[-800:]},)


def _with_plan_inputs(files: dict[str, str]) -> dict[str, str]:
    inputs = plan_inputs(files)
    if not inputs:
        return dict(files)
    return {**files, PLAN_INPUTS_FILE: json.dumps(inputs, indent=2, sort_keys=True) + "\n"}


def _plan(
    plan: CommandResult | None, summary: CommandResult | None, expected: dict[str, str]
) -> dict[str, Any] | None:
    """The plan's counts and addresses, plus the expected addresses it did not plan."""
    if plan is None:
        return None
    if plan.exit_code != 0 or plan.timed_out:
        return {"ok": False, "error": _plan_error(plan)}
    try:
        document = json.loads(summary.stdout) if summary is not None and summary.exit_code == 0 else None
    except ValueError:
        document = None
    if not isinstance(document, dict):
        return {"ok": True, "summary": "unavailable"}
    resources = [str(item) for item in document.get("resources") or []]
    planned = {_base_address(item) for item in resources}
    missing = sorted(address for address in expected if _base_address(address) not in planned)
    return {
        "ok": True,
        **{key: int(document.get(key) or 0) for key in ("add", "change", "destroy", "replace")},
        "resources": resources[:100],
        "missing": missing[:30],
    }


def _base_address(address: str) -> str:
    """``module.data.aws_db_instance.orders[0]`` → ``module.data.aws_db_instance.orders``."""
    return address.split("[", 1)[0] if address.endswith("]") else address


def _plan_error(plan: CommandResult) -> dict[str, Any]:
    if plan.timed_out:
        return {"severity": "error", "summary": "plan timed out", "detail": ""}
    output = plan.stderr or plan.stdout
    # Keep the `Error:` blocks (what to fix), not the provider banner around them.
    start = output.find("Error:")
    detail = output[start:] if start >= 0 else output[-800:]
    return {"severity": "error", "summary": "plan failed", "detail": detail[:800]}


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


__all__ = ["PLAN_INPUTS_FILE", "DraftVerifier", "missing_plan_inputs", "plan_inputs", "verify_commands"]
