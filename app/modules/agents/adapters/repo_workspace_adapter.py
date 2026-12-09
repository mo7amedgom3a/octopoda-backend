"""The analyst's sandbox, over evidence's ``CommandSandboxPort``.

Evidence owns the sandbox: it provisions it, enforces the argv allowlist and the write policy. This
adapter only translates the agents-side DTOs, so the agents application never imports evidence.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

from app.modules.agents.ports.outbound import (
    RepoCommandOutcome,
    RepoWorkspace,
    RepoWorkspaceRequest,
)
from app.modules.evidence.ports.inbound import (
    CommandSandboxPort,
    SandboxCommandRequest,
    SandboxSessionRequest,
)


class EvidenceRepoWorkspace:
    def __init__(self, sandbox: CommandSandboxPort, session_id: str) -> None:
        self._sandbox = sandbox
        self._session_id = session_id
        self._counter = 0

    async def run(
        self, argv: Sequence[str], *, cwd: str = "", timeout_seconds: int = 180
    ) -> RepoCommandOutcome:
        self._counter += 1
        result = await self._sandbox.exec(
            self._session_id,
            SandboxCommandRequest(
                id=f"repo_command_{self._counter}",
                argv=tuple(argv),
                cwd=cwd,
                timeout_seconds=timeout_seconds,
            ),
        )
        return RepoCommandOutcome(
            exit_code=result.exit_code,
            stdout=result.stdout,
            stderr=result.stderr,
            timed_out=result.timed_out,
            duration_ms=result.duration_ms,
        )

    async def write(self, files: dict[str, str]) -> None:
        await self._sandbox.write(self._session_id, files)

    async def read(self, paths: Sequence[str]) -> dict[str, str]:
        return await self._sandbox.read(self._session_id, list(paths))

    async def close(self) -> None:
        await self._sandbox.close(self._session_id)


class EvidenceRepoWorkspaces:
    def __init__(self, sandbox: CommandSandboxPort) -> None:
        self._sandbox = sandbox

    async def open(self, request: RepoWorkspaceRequest) -> RepoWorkspace:
        session_id = await self._sandbox.open(
            SandboxSessionRequest(
                run_id=request.run_id or uuid4(),
                org_id=request.org_id,
                project_id=request.project_id,
                architecture_id=request.architecture_id,
                files=dict(request.files),
                root_path=request.root_path,
                roots=request.roots,
            )
        )
        return EvidenceRepoWorkspace(self._sandbox, session_id)


__all__ = ["EvidenceRepoWorkspace", "EvidenceRepoWorkspaces"]
