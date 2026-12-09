"""A repository checkout an agent can explore: open, run allowlisted commands, write, close.

Two backends behind one port:

- **local** (development, tests): one temporary directory per session, reused command to command, so
  ``tofu init`` is paid once and ``rg`` is instant.
- **remote** (``execution``/``http``): the sandbox is one-shot, so every ``exec`` re-materializes the
  session's files in a fresh sandbox and runs one command there. Slower, but nothing long-lived to
  secure, and the same policy applies.

The files live in the session (bounded), so ``read``/``write`` never depend on a sandbox being alive.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from app.core.logging import get_logger
from app.modules.evidence.application.command_policy import (
    MAX_WRITE_FILES,
    CommandNotAllowedError,
    check_command,
    check_write,
)
from app.modules.evidence.application.source_scan import check_files
from app.modules.evidence.infrastructure.sandbox.local import LocalSandbox, UnsafeSandboxPathError
from app.modules.evidence.ports.inbound import (
    SandboxCommandRequest,
    SandboxSessionRequest,
    SandboxSessionResult,
)
from app.modules.evidence.ports.outbound import SandboxCommand, SandboxRunner, ScanPlan
from app.shared.clock import utcnow

log = get_logger(__name__)

SESSION_TTL_SECONDS = 1800
MAX_SESSIONS = 32
MAX_OUTPUT_CHARS = 16_000
REMOTE_COMMAND_TIMEOUT_SECONDS = 180


@dataclass(slots=True)
class _Session:
    id: str
    request: SandboxSessionRequest
    files: dict[str, str]
    created_at: float
    root: Path | None = None
    directory: tempfile.TemporaryDirectory[str] | None = field(default=None)


class RepoSandbox:
    """``CommandSandboxPort`` over the local or a remote sandbox backend."""

    def __init__(
        self,
        *,
        backend: str,
        local: LocalSandbox | None = None,
        remote: SandboxRunner | None = None,
        max_output_bytes: int = 16_000,
    ) -> None:
        self._backend = backend
        # The local sandbox keeps more than we hand back, so the truncation marker is ours.
        self._local = local or LocalSandbox(max_output_bytes=max(max_output_bytes * 4, 64_000))
        self._remote = remote
        self._sessions: dict[str, _Session] = {}
        self._lock = asyncio.Lock()

    async def open(self, request: SandboxSessionRequest) -> str:
        check_files(request.files)
        session = _Session(
            id=f"sandbox-{uuid4().hex}",
            request=request,
            files=dict(request.files),
            created_at=time.monotonic(),
        )
        if self._backend == "local":
            directory = tempfile.TemporaryDirectory(prefix="octopoda-repo-")
            root = await asyncio.to_thread(lambda: Path(directory.name).resolve())
            await asyncio.to_thread(self._write_local, root, session.files)
            session.root, session.directory = root, directory
        async with self._lock:
            self._evict_locked()
            self._sessions[session.id] = session
        return session.id

    async def exec(self, session_id: str, command: SandboxCommandRequest) -> SandboxSessionResult:
        session = self._require(session_id)
        checked = check_command(
            command.argv,
            cwd=command.cwd or self._session_root(session),
            timeout_seconds=command.timeout_seconds,
        )
        if session.root is not None:
            result = await self._local.run_in(
                session.root,
                SandboxCommand(
                    id=command.id,
                    argv=checked.argv,
                    cwd=checked.cwd,
                    timeout_seconds=checked.timeout_seconds,
                ),
            )
            return SandboxSessionResult(
                exit_code=result.exit_code,
                stdout=_cap(result.stdout),
                stderr=_cap(result.stderr),
                timed_out=result.timed_out,
                duration_ms=result.duration_ms,
            )
        return await self._remote_exec(session, checked.argv, checked.cwd, checked.timeout_seconds)

    async def write(self, session_id: str, files: dict[str, str]) -> None:
        session = self._require(session_id)
        if len(files) > MAX_WRITE_FILES:
            raise CommandNotAllowedError(f"at most {MAX_WRITE_FILES} files per write")
        roots = session.request.roots or (session.request.root_path or ".",)
        cleaned: dict[str, str] = {}
        for path, content in files.items():
            cleaned[check_write(path, content, roots=roots)] = content
        session.files.update(cleaned)
        if session.root is not None:
            await asyncio.to_thread(self._write_local, session.root, cleaned)

    async def read(self, session_id: str, paths: Sequence[str]) -> dict[str, str]:
        session = self._require(session_id)
        found: dict[str, str] = {}
        for path in paths:
            cleaned = _clean_read(path)
            if cleaned in session.files:
                found[cleaned] = session.files[cleaned]
        return found

    async def close(self, session_id: str) -> None:
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is not None and session.directory is not None:
            await asyncio.to_thread(session.directory.cleanup)

    # -- internals -------------------------------------------------------------------------------

    def _require(self, session_id: str) -> _Session:
        session = self._sessions.get(session_id)
        if session is None:
            raise CommandNotAllowedError("the sandbox session expired or was closed")
        if time.monotonic() - session.created_at > SESSION_TTL_SECONDS:
            self._sessions.pop(session_id, None)
            raise CommandNotAllowedError("the sandbox session expired")
        return session

    def _evict_locked(self) -> None:
        now = time.monotonic()
        for key, session in list(self._sessions.items()):
            if now - session.created_at > SESSION_TTL_SECONDS:
                self._sessions.pop(key, None)
        while len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions, key=lambda key: self._sessions[key].created_at)
            self._sessions.pop(oldest, None)

    @staticmethod
    def _session_root(session: _Session) -> str:
        return "." if session.request.root_path in {"", "."} else session.request.root_path

    @staticmethod
    def _write_local(root: Path, files: dict[str, str]) -> None:
        for relative, content in files.items():
            target = (root / relative).resolve()
            if target != root and not target.is_relative_to(root):
                raise UnsafeSandboxPathError(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    async def _remote_exec(
        self, session: _Session, argv: tuple[str, ...], cwd: str, timeout_seconds: int
    ) -> SandboxSessionResult:
        if self._remote is None:
            raise CommandNotAllowedError("no remote sandbox is configured")
        plan = ScanPlan(
            run_id=str(session.request.run_id),
            workspace_id=f"repo-{session.request.run_id}",
            org_id=str(session.request.org_id),
            architecture_id=str(session.request.architecture_id),
            project_id=str(session.request.project_id),
            version_id="",
            graph_revision=0,
            observed_at=utcnow().isoformat(),
            sandbox_backend=self._backend,
            files=dict(session.files),
            commands=(
                SandboxCommand(
                    id="repo_command",
                    argv=argv,
                    cwd=cwd,
                    timeout_seconds=min(timeout_seconds, REMOTE_COMMAND_TIMEOUT_SECONDS),
                ),
            ),
            addresses={},
            source_addresses={},
            image_key=session.request.image_key,
        )
        try:
            result = await self._remote.run(plan)
        except Exception as exc:  # noqa: BLE001 - the sandbox being down is data for the caller
            log.warning("evidence.repo_sandbox.failed", error=type(exc).__name__)
            return SandboxSessionResult(
                exit_code=1, stdout="", stderr=f"the sandbox failed: {type(exc).__name__}"
            )
        if result.error:
            return SandboxSessionResult(exit_code=1, stdout="", stderr=result.error[:500])
        executed = result.command("repo_command")
        if executed is None:
            return SandboxSessionResult(exit_code=1, stdout="", stderr="the command did not run")
        return SandboxSessionResult(
            exit_code=executed.exit_code,
            stdout=_cap(executed.stdout),
            stderr=_cap(executed.stderr),
            timed_out=executed.timed_out,
            duration_ms=executed.duration_ms,
        )


def _cap(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + "\n… (truncated)"


def _clean_read(path: str) -> str:
    value = (path or "").strip().lstrip("/")
    if not value or value.startswith("..") or "/../" in f"/{value}/" or "\\" in value:
        raise CommandNotAllowedError(f"unsafe path {path!r}")
    return value


__all__ = ["MAX_OUTPUT_CHARS", "SESSION_TTL_SECONDS", "RepoSandbox"]
