"""Local sandbox: run the toolchain on the worker for development and tests.

This is **not** a security boundary — it exists so `make dev`/CI can exercise the scan pipeline
without an execution node. Production is refused by ``Settings._require_sandbox_outside_local``.
Even here the process gets a minimal environment (no cloud credentials), no shell, a scratch
working directory and per-command timeouts.
"""

import asyncio
import os
import time
from pathlib import Path

from app.modules.evidence.ports.outbound import (
    CommandResult,
    SandboxCommand,
    SandboxResult,
    ScanPlan,
)

#: Host variables that may be inherited. Everything else is dropped; cloud credentials in
#: particular must never reach a scanner.
_ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "TZ")
_FORBIDDEN_PREFIXES = ("AWS_", "TF_VAR_", "CLOUDFLARE_", "GOOGLE_", "AZURE_")


class UnsafeSandboxPathError(ValueError):
    pass


def _safe_path(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if candidate != root and not candidate.is_relative_to(root):
        raise UnsafeSandboxPathError(relative)
    return candidate


def _environment(root: Path, command: SandboxCommand) -> dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_ALLOWLIST if key in os.environ}
    env.update(
        {
            "HOME": str(root),
            "TMPDIR": str(root),
            "TF_IN_AUTOMATION": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    for item in command.env:
        key, separator, value = item.partition("=")
        if not separator or not key:
            raise ValueError(f"invalid sandbox env entry {item!r}")
        env[key] = value
    forbidden = sorted(key for key in env if key.startswith(_FORBIDDEN_PREFIXES))
    if forbidden:
        raise ValueError(f"refusing to pass credentials to the sandbox: {', '.join(forbidden)}")
    return env


def _write_files(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        target = _safe_path(root, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


class LocalSandbox:
    def __init__(self, *, max_output_bytes: int = 1_000_000) -> None:
        self._max_output = max_output_bytes

    async def run(self, plan: ScanPlan) -> SandboxResult:
        import tempfile  # noqa: PLC0415 - only needed when a run starts

        with tempfile.TemporaryDirectory(prefix="octopoda-scan-") as directory:
            root = await asyncio.to_thread(lambda: Path(directory).resolve())
            try:
                await asyncio.to_thread(_write_files, root, plan.files)
            except (UnsafeSandboxPathError, ValueError) as exc:
                return SandboxResult(commands=(), error=str(exc))
            results: list[CommandResult] = []
            for command in plan.commands:
                results.append(await self.run_in(root, command))
        return SandboxResult(commands=tuple(results))

    async def run_in(self, root: Path, command: SandboxCommand) -> CommandResult:
        """Run one command inside an existing directory (a session keeps its own root)."""
        try:
            cwd = await asyncio.to_thread(_safe_path, root, command.cwd or ".")
            env = await asyncio.to_thread(_environment, root, command)
        except (UnsafeSandboxPathError, ValueError) as exc:
            return CommandResult(
                id=command.id,
                exit_code=126,
                stdout="",
                stderr=str(exc),
                timed_out=False,
                duration_ms=0,
            )
        started = time.perf_counter()
        try:
            process = await asyncio.create_subprocess_exec(
                *command.argv,
                cwd=cwd,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return CommandResult(
                id=command.id,
                exit_code=127,
                stdout="",
                stderr=f"tool not found: {command.argv[0]}",
                timed_out=False,
                duration_ms=0,
            )
        except OSError as exc:
            return CommandResult(
                id=command.id,
                exit_code=126,
                stdout="",
                stderr=str(exc),
                timed_out=False,
                duration_ms=0,
            )

        timed_out = False
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=max(1, command.timeout_seconds)
            )
        except TimeoutError:
            timed_out = True
            process.kill()
            stdout, stderr = await process.communicate()
        duration_ms = int((time.perf_counter() - started) * 1000)
        return CommandResult(
            id=command.id,
            exit_code=124 if timed_out else int(process.returncode or 0),
            stdout=stdout.decode("utf-8", "replace")[: self._max_output],
            stderr=stderr.decode("utf-8", "replace")[: self._max_output],
            timed_out=timed_out,
            duration_ms=duration_ms,
        )


__all__ = ["LocalSandbox", "UnsafeSandboxPathError"]
