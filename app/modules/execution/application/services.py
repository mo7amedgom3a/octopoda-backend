"""Workspace use cases: create, read, stop/start/delete, terminal tickets, and status recording.

Write flow: the API inserts a PENDING row and commits, then :meth:`WorkspaceService.launch` starts the
lifecycle workflow. From then on only the workflow (through :class:`StatusRecorder`) changes status;
user actions become workflow signals. This keeps one writer per workspace and makes retries safe.
"""

import secrets
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, encode
from app.core.logging import get_logger
from app.modules.execution.application.dto import StatusUpdate, TerminalTicketView
from app.modules.execution.application.policy import (
    ERROR_IDEMPOTENCY,
    ERROR_LIMIT,
    ERROR_NOT_FOUND,
    ERROR_STATE,
    ERROR_UNAVAILABLE,
    ensure_project_visible,
    require_read,
    require_run,
)
from app.modules.execution.domain.entities import TerminalTicket, Workspace
from app.modules.execution.domain.exceptions import InvalidTransitionError
from app.modules.execution.domain.repositories import TerminalTicketRepository, WorkspaceRepository
from app.modules.execution.domain.value_objects import (
    ImageKey,
    Profile,
    WorkspaceSignal,
    WorkspaceStatus,
)
from app.modules.execution.ports.outbound import TicketSigner, WorkspaceOrchestrator
from app.shared.authz import ActorContext
from app.shared.clock import utcnow

log = get_logger(__name__)

TERMINAL_PROTOCOL = "octopoda.terminal.v1"
TICKET_TYPE = "terminal"


class UnavailableError(OctopodaError):
    status_code = 503
    code = ERROR_UNAVAILABLE


class ImageRejectedError(OctopodaError):
    status_code = 422
    code = "OCTO_EXEC_IMAGE_REJECTED"


class LimitError(OctopodaError):
    status_code = 429
    code = ERROR_LIMIT


def public_id(workspace_id: UUID) -> str:
    return encode(IdPrefix.WORKSPACE, workspace_id)


def workflow_id_for(workspace_id: UUID) -> str:
    return f"workspace-{workspace_id}"


class WorkspaceService:
    def __init__(
        self,
        workspaces: WorkspaceRepository,
        tickets: TerminalTicketRepository,
        *,
        orchestrator: WorkspaceOrchestrator | None,
        signer: TicketSigner,
        settings: Settings,
    ) -> None:
        self._workspaces = workspaces
        self._tickets = tickets
        self._orchestrator = orchestrator
        self._signer = signer
        self._settings = settings

    # --- create ------------------------------------------------------------------------------

    async def create(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        profile: Profile,
        image_key: ImageKey,
        ttl_minutes: int | None,
        idempotency_key: str,
    ) -> tuple[Workspace, bool]:
        """Insert a PENDING workspace. Returns ``(workspace, replayed)``; commit before :meth:`launch`."""
        require_run(actor)
        ensure_project_visible(actor, project_id)
        if image_key == ImageKey.SCANNER:
            raise ImageRejectedError("The scanner image is reserved for internal scans")
        if not self._settings.execution_enabled:
            raise UnavailableError("Sandboxes are disabled on this deployment")

        existing = await self._workspaces.get_by_key(actor.org_id, idempotency_key)
        if existing is not None:
            return self._replay(existing, project_id, profile, image_key), True

        limit = self._settings.execution_max_active_per_org
        if await self._workspaces.count_active(actor.org_id, exclude_images=[ImageKey.SCANNER]) >= limit:
            raise LimitError(
                f"Your organization already has {limit} active sandbox(es); delete one first",
                details={"limit": limit},
            )

        ttl = min(
            ttl_minutes or self._settings.execution_default_ttl_minutes,
            self._settings.execution_max_ttl_minutes,
        )
        now = utcnow()
        workspace = Workspace(
            org_id=actor.org_id,
            project_id=project_id,
            created_by=actor.actor,
            profile=profile,
            image_key=image_key,
            idempotency_key=idempotency_key,
            expires_at=now + timedelta(minutes=ttl),
            created_at=now,
            updated_at=now,
        )
        workspace.workflow_id = workflow_id_for(workspace.id)
        inserted = await self._workspaces.insert(workspace)
        if inserted is None:  # lost an idempotency race
            raced = await self._workspaces.get_by_key(actor.org_id, idempotency_key)
            if raced is None:
                raise ConflictError("Workspace creation conflicted; retry", code=ERROR_STATE)
            return self._replay(raced, project_id, profile, image_key), True
        return inserted, False

    @staticmethod
    def _replay(existing: Workspace, project_id: UUID, profile: Profile, image_key: ImageKey) -> Workspace:
        if (existing.project_id, existing.profile, existing.image_key) != (project_id, profile, image_key):
            raise ConflictError(
                "Idempotency-Key was already used with a different request", code=ERROR_IDEMPOTENCY
            )
        return existing

    async def launch(self, workspace: Workspace) -> None:
        """Start the lifecycle workflow after the row is committed (no-op on replays)."""
        if workspace.status != WorkspaceStatus.PENDING:
            return
        orchestrator = self._require_orchestrator()
        ttl_seconds = max(60, int((workspace.expires_at - utcnow()).total_seconds()))
        await orchestrator.start_lifecycle(
            workspace, workspace_public_id=public_id(workspace.id), ttl_seconds=ttl_seconds
        )

    # --- read --------------------------------------------------------------------------------

    async def load(self, actor: ActorContext, workspace_id: UUID) -> Workspace:
        require_read(actor)
        workspace = await self._workspaces.get(workspace_id)
        if workspace is None or workspace.org_id != actor.org_id or workspace.image_key == ImageKey.SCANNER:
            # Scan sandboxes are internal: they never appear as a user workspace.
            raise NotFoundError("Workspace not found", code=ERROR_NOT_FOUND)
        ensure_project_visible(actor, workspace.project_id)
        return workspace

    async def list_for_project(
        self, actor: ActorContext, project_id: UUID, *, include_deleted: bool = False
    ) -> list[Workspace]:
        require_read(actor)
        ensure_project_visible(actor, project_id)
        return await self._workspaces.list_for_project(
            actor.org_id,
            project_id,
            include_deleted=include_deleted,
            limit=50,
            exclude_images=[ImageKey.SCANNER],
        )

    # --- lifecycle actions (signals) --------------------------------------------------------

    async def stop(self, actor: ActorContext, workspace_id: UUID) -> Workspace:
        return await self._signal(actor, workspace_id, WorkspaceSignal.STOP, {WorkspaceStatus.READY})

    async def start(self, actor: ActorContext, workspace_id: UUID) -> Workspace:
        return await self._signal(actor, workspace_id, WorkspaceSignal.START, {WorkspaceStatus.STOPPED})

    async def delete(self, actor: ActorContext, workspace_id: UUID) -> Workspace:
        workspace = await self.load(actor, workspace_id)
        require_run(actor)
        if workspace.status in {WorkspaceStatus.DELETING, WorkspaceStatus.DELETED}:
            return workspace  # idempotent
        return await self._signal(
            actor,
            workspace_id,
            WorkspaceSignal.DELETE,
            {s for s in WorkspaceStatus if s not in {WorkspaceStatus.DELETING, WorkspaceStatus.DELETED}},
            loaded=workspace,
        )

    async def _signal(
        self,
        actor: ActorContext,
        workspace_id: UUID,
        signal: WorkspaceSignal,
        allowed_from: set[WorkspaceStatus],
        loaded: Workspace | None = None,
    ) -> Workspace:
        workspace = loaded or await self.load(actor, workspace_id)
        require_run(actor)
        if workspace.status not in allowed_from:
            raise ConflictError(
                f"Cannot {signal.value} a workspace that is {workspace.status.value}", code=ERROR_STATE
            )
        if workspace.workflow_id is None:
            raise ConflictError("Workspace has no lifecycle workflow", code=ERROR_STATE)
        await self._require_orchestrator().signal(workspace.workflow_id, signal)
        return workspace

    # --- terminal ----------------------------------------------------------------------------

    async def issue_terminal_ticket(self, actor: ActorContext, workspace_id: UUID) -> TerminalTicketView:
        workspace = await self.load(actor, workspace_id)
        require_run(actor)
        if workspace.status != WorkspaceStatus.READY or workspace.container_id is None:
            raise ConflictError(
                f"Workspace is {workspace.status.value}; a terminal needs a ready workspace", code=ERROR_STATE
            )
        if not self._signer.available:
            raise UnavailableError("Terminal tickets are not configured on this deployment")

        ws_public = public_id(workspace.id)
        now = utcnow()
        ttl = self._settings.execution_ticket_ttl_seconds
        expires_at = now + timedelta(seconds=ttl)
        jti = secrets.token_urlsafe(16)
        claims: dict[str, Any] = {
            "iss": self._settings.auth_jwt_issuer,
            "aud": self._settings.execution_ticket_audience,
            "sub": actor.actor.id,
            "iat": now,
            "exp": expires_at,
            "jti": jti,
            "typ": TICKET_TYPE,
            "org": encode(IdPrefix.ORGANIZATION, workspace.org_id),
            "ws": ws_public,
            "cid": workspace.container_id,
            "node": workspace.node_id,
        }
        token = self._signer.sign(claims)
        await self._tickets.insert(
            TerminalTicket(
                org_id=workspace.org_id,
                workspace_id=workspace.id,
                issued_to=actor.actor,
                jti=jti,
                node_id=workspace.node_id,
                issued_at=now,
                expires_at=expires_at,
            )
        )
        path = f"/exec/v1/workspaces/{ws_public}/terminal"
        base = self._settings.execution_gateway_public_url
        return TerminalTicketView(
            ticket=token,
            workspace_id=ws_public,
            path=path,
            url=f"{base.rstrip('/')}{path}" if base else None,
            protocol=TERMINAL_PROTOCOL,
            expires_at=expires_at,
            ttl_seconds=ttl,
        )

    def _require_orchestrator(self) -> WorkspaceOrchestrator:
        if self._orchestrator is None:
            raise UnavailableError("Workflow engine is unavailable; try again shortly", retryable=True)
        return self._orchestrator


class StatusRecorder:
    """Applies status updates sent by the lifecycle workflow (idempotent, state-machine checked)."""

    def __init__(self, workspaces: WorkspaceRepository) -> None:
        self._workspaces = workspaces

    async def apply(self, update: StatusUpdate, *, at: datetime | None = None) -> bool:
        workspace = await self._workspaces.get_for_update(UUID(update.workspace_id))
        if workspace is None:
            log.warning("execution.status.unknown_workspace", workspace_id=update.workspace_id)
            return False
        target = WorkspaceStatus(update.status)
        try:
            changed = workspace.transition_to(target, at=at or utcnow())
        except InvalidTransitionError as exc:
            # A late/duplicate update must never corrupt state; log and ignore.
            log.warning("execution.status.rejected", workspace_id=update.workspace_id, error=str(exc))
            return False
        for field in ("node_id", "container_id", "runtime"):
            value = getattr(update, field)
            if value:
                setattr(workspace, field, value)
        if update.error is not None:
            workspace.error = update.error
        await self._workspaces.update(workspace)
        log.info(
            "execution.status.applied",
            workspace_id=update.workspace_id,
            status=target.value,
            changed=changed,
        )
        return changed
