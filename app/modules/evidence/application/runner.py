"""The in-process scan runner: prepare → local sandbox → ingest, committing per phase.

The Temporal workflow runs the same ``ScanPipeline`` through activities; this runner is the
``evidence_temporal_enabled=false`` path used by `make dev` and tests. Failures are recorded on the
run, never raised to the API task.
"""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.modules.evidence.application.policy import ERROR_RUN_STATE
from app.modules.evidence.application.scan import RunNotRunnableError, ScanPipeline
from app.modules.evidence.ports.outbound import SandboxRunner

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
PipelineFactory = Callable[[AsyncSession], ScanPipeline]

#: Keep strong references so an in-process task is never garbage-collected mid-run.
_TASKS: set[asyncio.Task[None]] = set()
#: Enqueue is called again on an idempotent replay; one in-process task per run is enough.
_STARTED: set[UUID] = set()


class RunRunner:
    def __init__(
        self,
        *,
        pipeline: PipelineFactory,
        sandbox: SandboxRunner,
        sessions: SessionFactory = session_scope,
    ) -> None:
        self._pipeline = pipeline
        self._sandbox = sandbox
        self._sessions = sessions

    async def run(self, run_id: UUID) -> None:
        try:
            async with self._sessions() as session:
                plan = await self._pipeline(session).prepare(run_id)
                await session.commit()
            result = await self._sandbox.run(plan)
            async with self._sessions() as session:
                await self._pipeline(session).ingest(run_id, plan, result)
                await session.commit()
        except RunNotRunnableError as exc:
            await self._fail(run_id, ERROR_RUN_STATE, str(exc))
        except Exception as exc:  # noqa: BLE001 - the run row is the failure surface
            await self._fail(run_id, "OCTO_EV_500_SCAN", f"{exc.__class__.__name__}: {exc}")

    async def _fail(self, run_id: UUID, code: str, message: str) -> None:
        try:
            async with self._sessions() as session:
                await self._pipeline(session).fail(run_id, code, message)
                await session.commit()
        except Exception:  # noqa: BLE001 - a failed failure record must not crash the task
            return


def start_in_process(runner: RunRunner, run_id: UUID) -> None:
    if run_id in _STARTED:
        return
    _STARTED.add(run_id)
    task = asyncio.create_task(runner.run(run_id), name=f"evidence-{run_id}")
    _TASKS.add(task)

    def _done(_: asyncio.Task[None]) -> None:
        _TASKS.discard(task)
        _STARTED.discard(run_id)

    task.add_done_callback(_done)


__all__ = ["RunRunner", "start_in_process"]
