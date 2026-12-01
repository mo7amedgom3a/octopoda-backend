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


@activity.defn(name="execution.create_scan_workspace")
async def create_scan_workspace(request: dict[str, Any]) -> dict[str, str]:
    """Create (or replay) the workspace row for one ephemeral scan; commits before provisioning."""
    from app.api.deps import build_scan_workspace_service  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle
    from app.core.db.session import session_scope  # noqa: PLC0415 - avoids an import cycle
    from app.modules.execution.application.sandbox import (  # noqa: PLC0415
        decode_org,
        decode_project,
        public_workspace_id,
    )
    from app.shared.vocabulary import ActorRef  # noqa: PLC0415 - avoids an import cycle

    async with session_scope() as session:
        service = build_scan_workspace_service(session, get_settings())
        workspace = await service.create(
            org_id=decode_org(str(request["org_id"])),
            project_id=decode_project(str(request["project_id"])),
            actor=ActorRef.model_validate(request["user"]),
            idempotency_key=str(request["idempotency_key"]),
            ttl_seconds=int(request["ttl_seconds"]),
        )
        await session.commit()
        return {
            "workspace_uuid": str(workspace.id),
            "workspace_id": public_workspace_id(workspace.id),
        }


__all__ = ["create_scan_workspace", "record_workspace_status"]
