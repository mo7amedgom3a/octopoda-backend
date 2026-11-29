"""Python-side activities for the workspace lifecycle (database writes only).

Sandbox operations are Go activities on the ``octopoda-execution`` task queue; this worker never
touches containerd.
"""

from typing import Any

from temporalio import activity


@activity.defn(name="execution.record_workspace_status")
async def record_workspace_status(update: dict[str, Any]) -> bool:
    """Persist one status change requested by the lifecycle workflow (idempotent)."""
    from app.api.deps import record_workspace_status as record  # noqa: PLC0415 - avoids an import cycle
    from app.modules.execution.application.dto import StatusUpdate  # noqa: PLC0415

    return await record(
        StatusUpdate(
            workspace_id=str(update["workspace_id"]),
            status=str(update["status"]),
            node_id=update.get("node_id"),
            container_id=update.get("container_id"),
            runtime=update.get("runtime"),
            error=update.get("error"),
        )
    )


__all__ = ["record_workspace_status"]
