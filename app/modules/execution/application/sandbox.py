"""Ephemeral scan workspaces.

A scan sandbox is not a user workspace: it is created by ``SandboxRunWorkflow``, provisioned with
the scanner image, used for one run and destroyed. It still gets a ``execution.workspaces`` row so
the node, status and tenancy are auditable, but it has its own per-org cap and no lifecycle
workflow/signals.
"""

from datetime import timedelta
from uuid import UUID

from app.core.config import Settings
from app.core.errors import ForbiddenError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, encode
from app.modules.execution.domain.entities import Workspace
from app.modules.execution.domain.repositories import WorkspaceRepository
from app.modules.execution.domain.value_objects import (
    ImageKey,
    Profile,
    WorkspaceStatus,
)
from app.shared.clock import utcnow
from app.shared.vocabulary import ActorRef

ERROR_CAPACITY = "OCTO_EXEC_CAPACITY_EXCEEDED"
ERROR_UNAVAILABLE = "OCTO_EXEC_UNAVAILABLE"
ERROR_INVALID = "OCTO_EXEC_INVALID_REQUEST"
ERROR_NOT_FOUND = "OCTO_EXEC_NOT_FOUND"

MAX_IDEMPOTENCY_KEY = 255


class SandboxCapacityError(OctopodaError):
    status_code = 429
    code = ERROR_CAPACITY


class SandboxUnavailableError(OctopodaError):
    status_code = 503
    code = ERROR_UNAVAILABLE


class InvalidSandboxRequestError(OctopodaError):
    status_code = 422
    code = ERROR_INVALID


class ScanWorkspaceService:
    """Create/replay the workspace row for one scan; the workflow owns status afterwards."""

    def __init__(self, workspaces: WorkspaceRepository, *, settings: Settings) -> None:
        self._workspaces = workspaces
        self._settings = settings

    async def create(
        self,
        *,
        org_id: UUID,
        project_id: UUID,
        actor: ActorRef,
        idempotency_key: str,
        ttl_seconds: int,
    ) -> Workspace:
        if not self._settings.execution_enabled:
            raise SandboxUnavailableError("Sandboxes are disabled on this deployment")
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise InvalidSandboxRequestError("idempotency_key must be 1..255 characters")
        existing = await self._workspaces.get_by_key(org_id, idempotency_key)
        if existing is not None:
            return existing

        limit = max(1, self._settings.execution_max_active_scans_per_org)
        active = await self._workspaces.count_active(org_id, images=[ImageKey.SCANNER])
        if active >= limit:
            raise SandboxCapacityError(
                f"Your organization already has {limit} running scan sandbox(es); retry shortly",
                details={"limit": limit},
            )

        ttl = max(60, min(ttl_seconds, self._settings.execution_max_ttl_minutes * 60))
        now = utcnow()
        workspace = Workspace(
            org_id=org_id,
            project_id=project_id,
            created_by=actor,
            profile=Profile.SMALL,
            image_key=ImageKey.SCANNER,
            status=WorkspaceStatus.PENDING,
            idempotency_key=idempotency_key,
            expires_at=now + timedelta(seconds=ttl),
            created_at=now,
            updated_at=now,
        )
        inserted = await self._workspaces.insert(workspace)
        if inserted is None:  # lost the idempotency race
            raced = await self._workspaces.get_by_key(org_id, idempotency_key)
            if raced is None:  # pragma: no cover - impossible after a unique conflict
                raise InvalidSandboxRequestError("Scan workspace creation conflicted; retry")
            return raced
        return inserted


def public_workspace_id(workspace_id: UUID) -> str:
    return encode(IdPrefix.WORKSPACE, workspace_id)


def decode_project(value: str) -> UUID:
    from app.core.ids import decode  # noqa: PLC0415 - small local import keeps the header tidy

    try:
        return decode(value, IdPrefix.PROJECT)
    except ValueError as exc:
        raise NotFoundError("Project not found", code=ERROR_NOT_FOUND) from exc


def decode_org(value: str) -> UUID:
    from app.core.ids import decode  # noqa: PLC0415 - small local import keeps the header tidy

    try:
        return decode(value, IdPrefix.ORGANIZATION)
    except ValueError as exc:
        raise ForbiddenError("Organization not found", code=ERROR_NOT_FOUND) from exc


__all__ = [
    "ERROR_CAPACITY",
    "ERROR_INVALID",
    "ERROR_NOT_FOUND",
    "ERROR_UNAVAILABLE",
    "InvalidSandboxRequestError",
    "SandboxCapacityError",
    "SandboxUnavailableError",
    "ScanWorkspaceService",
    "decode_org",
    "decode_project",
    "public_workspace_id",
]
