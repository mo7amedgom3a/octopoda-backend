"""``terraform fmt``/``init``/``validate`` for an exported module.

Separate from the renderer on purpose: rendering is pure and must stay testable offline; this step
shells out to the Terraform CLI and turns its output into diagnostics. ``fmt`` is always checked;
``init``/``validate`` run only when a provider plugin directory is configured, because ``init`` needs
the pinned provider (a cache locally, network in CI).
"""

import asyncio
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from app.modules.terraform.ports.inbound import HclDiagnosticDTO

FMT_FAILED = "OCTO_TF_422_FMT"
VALIDATE_FAILED = "OCTO_TF_422_VALIDATE"
INIT_FAILED = "OCTO_TF_422_INIT"
CLI_MISSING = "OCTO_TF_422_NO_TERRAFORM"

DEFAULT_TIMEOUT = 60


@dataclass(frozen=True, slots=True)
class ValidationResult:
    validated: str  # 'fmt' | 'full' | 'skipped'
    ok: bool
    diagnostics: list[HclDiagnosticDTO] = field(default_factory=list)


async def validate_module(  # noqa: PLR0911 - one branch per validation outcome
    files: dict[str, str],
    *,
    workdir: Path,
    plugin_dir: str | None = None,
) -> ValidationResult:
    """Write the module to ``workdir`` and validate it; never mutates the rendered bytes."""
    binary = shutil.which("terraform")
    if binary is None:
        return ValidationResult(
            validated="skipped",
            ok=True,
            diagnostics=[
                HclDiagnosticDTO(
                    level="warning",
                    code=CLI_MISSING,
                    message="terraform CLI not found; the export was not validated",
                )
            ],
        )
    unsafe = await asyncio.to_thread(_write_files, files, workdir)
    if unsafe is not None:
        return ValidationResult(
            validated="skipped",
            ok=False,
            diagnostics=[
                HclDiagnosticDTO(level="error", code=FMT_FAILED, message=f"unsafe artifact path: {unsafe}")
            ],
        )

    fmt = await _run([binary, "fmt", "-check", "-recursive", "-diff"], workdir, DEFAULT_TIMEOUT)
    if fmt.code != 0:
        return ValidationResult(
            validated="fmt",
            ok=False,
            diagnostics=_diagnostics(FMT_FAILED, fmt.output, "fmt"),
        )
    if plugin_dir is None:
        return ValidationResult(validated="fmt", ok=True, diagnostics=[])

    init = await _run(
        [binary, "init", "-backend=false", "-input=false", "-plugin-dir", plugin_dir],
        workdir,
        DEFAULT_TIMEOUT,
    )
    if init.code != 0:
        return ValidationResult(
            validated="fmt", ok=False, diagnostics=_diagnostics(INIT_FAILED, init.output, "init")
        )
    validate = await _run([binary, "validate", "-no-color"], workdir, DEFAULT_TIMEOUT)
    if validate.code != 0:
        return ValidationResult(
            validated="full",
            ok=False,
            diagnostics=_diagnostics(VALIDATE_FAILED, validate.output, "validate"),
        )
    return ValidationResult(validated="full", ok=True, diagnostics=[])


def _write_files(files: dict[str, str], workdir: Path) -> str | None:
    """Write the module, refusing a path that would escape the work directory."""
    root = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    for path, content in files.items():
        target = (workdir / path).resolve()
        if not target.is_relative_to(root):
            return path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return None


@dataclass(frozen=True, slots=True)
class _Process:
    code: int
    output: str


async def _run(command: list[str], cwd: Path, seconds: float) -> _Process:
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=seconds)
    except TimeoutError:
        process.kill()
        await process.wait()
        return _Process(code=1, output=f"{command[1]} timed out after {seconds:.0f}s")
    return _Process(code=process.returncode or 0, output=stdout.decode("utf-8", "replace"))


def _diagnostics(code: str, output: str, step: str) -> list[HclDiagnosticDTO]:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    message = "\n".join(lines[:40]) or f"terraform {step} failed"
    return [HclDiagnosticDTO(level="error", code=code, message=message)]


__all__ = ["ValidationResult", "validate_module"]
