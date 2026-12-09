"""Workspace use cases: create, read, stop/start/delete, terminal tickets, and status recording.

Write flow: the API inserts a PENDING row and commits, then :meth:`WorkspaceService.launch` starts the
lifecycle workflow. From then on only the workflow (through :class:`StatusRecorder`) changes status;
user actions become workflow signals. This keeps one writer per workspace and makes retries safe.
"""

import re
import secrets
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, encode
from app.core.logging import get_logger
from app.modules.execution.application.dto import FilesWritten, StatusUpdate, TerminalTicketView
from app.modules.execution.application.policy import (
    ERROR_IDEMPOTENCY,
    ERROR_LIMIT,
    ERROR_NO_ENGINE,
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
from app.modules.execution.ports.outbound import TerraformSource, TicketSigner, WorkspaceOrchestrator
from app.shared.audit import AuditAction, AuditEntry, AuditTrail, NullAuditTrail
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


class InvalidRequestError(OctopodaError):
    status_code = 422
    code = "OCTO_EXEC_INVALID_REQUEST"


class NodeWriteError(OctopodaError):
    """The node refused or failed to write the files (mapped from the workflow Update)."""

    status_code = 502
    code = "OCTO_EXEC_NODE_ERROR"


#: Rendered modules are small; this caps what one Load Terraform copies into a sandbox.
MAX_TERRAFORM_BYTES = 2 * 1024 * 1024

#: Statuses in which the caller's architecture sandbox is still "theirs" (not gone or failed).
LIVE_STATUSES = frozenset(
    {
        WorkspaceStatus.PENDING,
        WorkspaceStatus.PROVISIONING,
        WorkspaceStatus.READY,
        WorkspaceStatus.STOPPING,
        WorkspaceStatus.STOPPED,
    }
)


def folder_name(name: str, fallback: str) -> str:
    """A safe directory name for an architecture: ``Orders API`` → ``orders-api``."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48].strip("-")
    return slug or fallback


def terraform_readme(name: str, label: str, at: datetime) -> str:
    return (
        f"# {name}: Terraform from Octopoda\n\n"
        f"Rendered from {label} at {at.strftime('%Y-%m-%d %H:%M UTC')}. This copy lives only in\n"
        "this sandbox; edits here do not change the architecture.\n\n"
        "Layout: the root (main.tf, providers.tf, variables.tf, outputs.tf) calls one module per\n"
        "domain under modules/ (network, compute, data, messaging, edge, security, ...).\n\n"
        "Try:\n"
        "  tofu init -backend=false   # providers come from the offline mirror\n"
        "  tofu validate\n"
        "  tofu fmt -check -recursive\n"
        "  checkov -d . --compact\n"
        "  tflint --recursive         # the AWS ruleset is preinstalled\n\n"
        "There are no cloud credentials in this sandbox, so plan and apply against AWS will not work.\n"
    )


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
        terraform: TerraformSource | None = None,
        audit: AuditTrail | None = None,
    ) -> None:
        self._workspaces = workspaces
        self._tickets = tickets
        self._orchestrator = orchestrator
        self._signer = signer
        self._settings = settings
        self._terraform = terraform
        self._audit = audit or NullAuditTrail()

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
        architecture_id: UUID | None = None,
    ) -> tuple[Workspace, bool]:
        """Insert a PENDING workspace. Returns ``(workspace, replayed)``; commit before :meth:`launch`."""
        require_run(actor)
        ensure_project_visible(actor, project_id)
        if image_key == ImageKey.SCANNER:
            raise ImageRejectedError("The scanner image is reserved for internal scans")
        if not self._settings.execution_enabled:
            raise UnavailableError("Sandboxes are disabled on this deployment")
        if self._orchestrator is not None and not await self._orchestrator.engine_connected():
            raise UnavailableError(
                "No sandbox engine is connected to this environment, so a sandbox cannot start. "
                "Sandboxes run on the execution node; scans still work.",
                code=ERROR_NO_ENGINE,
            )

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
            architecture_id=architecture_id,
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

    async def find_for_architecture(self, actor: ActorContext, architecture_id: UUID) -> Workspace | None:
        """The caller's newest live sandbox opened for this architecture (the Terminal page's)."""
        require_read(actor)
        candidates = await self._workspaces.latest_for_architecture(
            actor.org_id, architecture_id, statuses=LIVE_STATUSES
        )
        for workspace in candidates:
            if workspace.created_by.id == actor.actor.id and workspace.image_key != ImageKey.SCANNER:
                ensure_project_visible(actor, workspace.project_id)
                return workspace
        return None

    # --- files -------------------------------------------------------------------------------

    async def write_terraform(
        self,
        actor: ActorContext,
        workspace_id: UUID,
        *,
        architecture_id: UUID,
        architecture_name: str,
        version_id: UUID | None = None,
        proposal_id: UUID | None = None,
    ) -> FilesWritten:
        """Render the architecture (a version, a proposal, or the head) into ``/workspace/<name>/``."""
        workspace = await self.load(actor, workspace_id)
        require_run(actor)
        if workspace.status != WorkspaceStatus.READY or workspace.workflow_id is None:
            raise ConflictError(
                f"Workspace is {workspace.status.value}; files need a ready workspace", code=ERROR_STATE
            )
        if self._terraform is None:
            raise UnavailableError("Terraform rendering is not available on this deployment")
        rendered = await self._terraform.render(
            actor.org_id, architecture_id, version_id=version_id, proposal_id=proposal_id
        )
        if rendered is None or not rendered.files:
            raise NotFoundError(
                "There is nothing to render for that version or proposal", code=ERROR_NOT_FOUND
            )

        folder = folder_name(architecture_name, "architecture")
        now = utcnow()
        files = {f"{folder}/{path.lstrip('/')}": content for path, content in rendered.files.items()}
        files[f"{folder}/README.octopoda"] = terraform_readme(architecture_name, rendered.label, now)
        size = sum(len(content.encode()) for content in files.values())
        if size > MAX_TERRAFORM_BYTES:
            raise InvalidRequestError(
                f"The rendered module is {size} bytes; at most {MAX_TERRAFORM_BYTES} fit in a sandbox"
            )

        result = await self._require_orchestrator().write_files(workspace.workflow_id, files)
        written = FilesWritten(
            path=f"/workspace/{folder}",
            files=int(result.get("files_written", len(files))),
            bytes=int(result.get("bytes_written", size)),
            label=rendered.label,
        )
        await self._audit.record(
            AuditEntry(
                org_id=actor.org_id,
                actor=actor.actor,
                action=AuditAction.WORKSPACE_FILES_WRITTEN,
                subject_type="workspace",
                subject_id=public_id(workspace.id),
                project_id=workspace.project_id,
                architecture_id=architecture_id,
                detail={"source": rendered.label, "files": written.files, "bytes": written.bytes},
            )
        )
        return written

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
