"""Temporal-backed workspace orchestration and the Ed25519 terminal-ticket signer."""

from contextlib import suppress
from functools import cached_property
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client, WorkflowUpdateFailedError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.ids import IdPrefix, encode
from app.modules.execution.application.policy import ERROR_STATE
from app.modules.execution.application.services import NodeWriteError
from app.modules.execution.domain.entities import Workspace
from app.modules.execution.domain.value_objects import WorkspaceSignal

LIFECYCLE_WORKFLOW = "WorkspaceLifecycleWorkflow"
WRITE_FILES_UPDATE = "write_files"


class TemporalWorkspaceOrchestrator:
    def __init__(self, client: Client, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    async def start_lifecycle(
        self, workspace: Workspace, *, workspace_public_id: str, ttl_seconds: int
    ) -> str:
        workflow_id = workspace.workflow_id or f"workspace-{workspace.id}"
        params: dict[str, Any] = {
            "workspace_uuid": str(workspace.id),
            "workspace_id": workspace_public_id,
            "org_id": encode(IdPrefix.ORGANIZATION, workspace.org_id),
            "project_id": encode(IdPrefix.PROJECT, workspace.project_id),
            "user_id": workspace.created_by.id,
            "profile": workspace.profile.value,
            "image_key": workspace.image_key.value,
            "ttl_seconds": ttl_seconds,
            "execution_task_queue": self._settings.execution_task_queue,
        }
        # A retry of the same create finds the workflow already owning this workspace.
        with suppress(WorkflowAlreadyStartedError):
            await self._client.start_workflow(
                LIFECYCLE_WORKFLOW,
                params,
                id=workflow_id,
                task_queue=self._settings.temporal_task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        return workflow_id

    async def signal(self, workflow_id: str, signal: WorkspaceSignal) -> None:
        await self._client.get_workflow_handle(workflow_id).signal(signal.value)

    async def engine_connected(self) -> bool:
        """A node worker polled the execution activity queue recently (Temporal keeps pollers for
        about a minute). An RPC failure is not proof of absence: the start goes ahead."""
        try:
            described = await self._client.workflow_service.describe_task_queue(
                DescribeTaskQueueRequest(
                    namespace=self._client.namespace,
                    task_queue=TaskQueue(name=self._settings.execution_task_queue),
                    task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY,
                )
            )
        except RPCError:
            return True
        return len(described.pollers) > 0

    async def write_files(self, workflow_id: str, files: dict[str, str]) -> dict[str, Any]:
        # An Update (not a signal) so the caller learns whether the node wrote them.
        try:
            result: dict[str, Any] = await self._client.get_workflow_handle(workflow_id).execute_update(
                WRITE_FILES_UPDATE, {"files": files}, result_type=dict
            )
        except WorkflowUpdateFailedError as exc:
            cause: BaseException | None = exc.cause
            while cause is not None and not isinstance(cause, ApplicationError):
                cause = cause.__cause__
            if isinstance(cause, ApplicationError) and cause.type == "OCTO_EXEC_NOT_RUNNING":
                raise ConflictError(cause.message, code=ERROR_STATE) from exc
            message = cause.message if isinstance(cause, ApplicationError) else str(exc)
            raise NodeWriteError(f"The sandbox could not take the files: {message}") from exc
        return result


class Ed25519TicketSigner:
    """Loads the private key lazily from ``EXECUTION_TICKET_PRIVATE_KEY_PATH`` (PEM, PKCS#8)."""

    def __init__(self, settings: Settings) -> None:
        self._path = settings.execution_ticket_private_key_path

    @cached_property
    def _key(self) -> Ed25519PrivateKey | None:
        if not self._path:
            return None
        path = Path(self._path)
        if not path.is_file():
            return None
        key = load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise TypeError(f"{self._path} is not an Ed25519 private key")
        return key

    @property
    def available(self) -> bool:
        return self._key is not None

    def sign(self, claims: dict[str, Any]) -> str:
        key = self._key
        if key is None:
            raise RuntimeError("terminal ticket signing key is not configured")
        return jwt.encode(claims, key, algorithm="EdDSA")
