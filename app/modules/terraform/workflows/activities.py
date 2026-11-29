"""Temporal activities (side effects: I/O, external tools)."""

from uuid import UUID

from temporalio import activity


@activity.defn
async def run_import(job_id: str) -> None:
    """Run one import job to completion; the runner records failures on the job itself.

    The runner is built lazily so importing this module (the worker's registry imports every
    module) does not pull the whole composition root at import time.
    """
    from app.api.deps import build_import_runner  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle

    await build_import_runner(get_settings()).run(UUID(job_id))


@activity.defn
async def run_export(job_id: str) -> None:
    """Render → validate → zip → store one export; failures are recorded on the job."""
    from app.api.deps import build_export_runner  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle

    await build_export_runner(get_settings()).run(UUID(job_id))


__all__ = ["run_export", "run_import"]
