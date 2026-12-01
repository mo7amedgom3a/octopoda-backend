"""Python activities for the evidence scan workflow.

Sandbox work happens inside the execution engine (a child workflow) or, for development, inside the
local sandbox activity. These activities only open short-lived sessions around the pipeline.
"""

from typing import Any
from uuid import UUID

from temporalio import activity

PREPARE_RUN = "evidence.prepare_run"
RUN_LOCAL_COMMANDS = "evidence.run_local_commands"
INGEST_RUN = "evidence.ingest_run"
FAIL_RUN = "evidence.fail_run"


@activity.defn(name=PREPARE_RUN)
async def prepare_run(run_id: str) -> dict[str, Any]:
    """Render the version, build the scan plan and create the step rows; commits the plan."""
    from app.api.deps import build_scan_pipeline  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle
    from app.core.db.session import session_scope  # noqa: PLC0415 - avoids an import cycle

    async with session_scope() as session:
        pipeline = build_scan_pipeline(session, get_settings())
        plan = await pipeline.prepare(UUID(run_id))
        await session.commit()
        return plan.to_payload()


@activity.defn(name=RUN_LOCAL_COMMANDS)
async def run_local_commands(plan: dict[str, Any]) -> dict[str, Any]:
    """Run the toolchain as a subprocess (development/test backend only)."""
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle
    from app.modules.evidence.infrastructure.sandbox.local import LocalSandbox  # noqa: PLC0415
    from app.modules.evidence.ports.outbound import ScanPlan  # noqa: PLC0415

    settings = get_settings()
    sandbox = LocalSandbox(max_output_bytes=settings.evidence_max_tool_output_bytes)
    result = await sandbox.run(ScanPlan.from_payload(plan))
    return result.to_payload()


@activity.defn(name=INGEST_RUN)
async def ingest_run(run_id: str, plan: dict[str, Any], result: dict[str, Any]) -> None:
    """Normalize the command outputs and append evidence; idempotent by content-addressed keys."""
    from app.api.deps import build_scan_pipeline  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle
    from app.core.db.session import session_scope  # noqa: PLC0415 - avoids an import cycle
    from app.modules.evidence.ports.outbound import SandboxResult, ScanPlan  # noqa: PLC0415

    async with session_scope() as session:
        pipeline = build_scan_pipeline(session, get_settings())
        await pipeline.ingest(UUID(run_id), ScanPlan.from_payload(plan), SandboxResult.from_payload(result))
        await session.commit()


@activity.defn(name=FAIL_RUN)
async def fail_run(run_id: str, code: str, message: str) -> None:
    from app.api.deps import build_scan_pipeline  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle
    from app.core.db.session import session_scope  # noqa: PLC0415 - avoids an import cycle

    async with session_scope() as session:
        pipeline = build_scan_pipeline(session, get_settings())
        await pipeline.fail(UUID(run_id), code, message)
        await session.commit()


__all__ = [
    "FAIL_RUN",
    "INGEST_RUN",
    "PREPARE_RUN",
    "RUN_LOCAL_COMMANDS",
    "fail_run",
    "ingest_run",
    "prepare_run",
    "run_local_commands",
]
