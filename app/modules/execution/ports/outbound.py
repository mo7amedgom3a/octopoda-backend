"""Capabilities the execution module needs from infrastructure and from other modules."""

from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.modules.execution.domain.entities import Workspace
from app.modules.execution.domain.value_objects import WorkspaceSignal


class WorkspaceOrchestrator(Protocol):
    """Durable lifecycle orchestration (Temporal in production)."""

    async def start_lifecycle(
        self, workspace: Workspace, *, workspace_public_id: str, ttl_seconds: int
    ) -> str:
        """Start the lifecycle workflow (idempotent per workspace) and return its id."""
        ...

    async def signal(self, workflow_id: str, signal: WorkspaceSignal) -> None: ...

    async def engine_connected(self) -> bool:
        """Whether a sandbox engine (node worker) is polling the execution task queue now. A
        workspace started without one sits in ``provisioning`` until the activity times out."""
        ...

    async def write_files(self, workflow_id: str, files: dict[str, str]) -> dict[str, Any]:
        """Write files under ``/workspace`` of a ready sandbox (a workflow Update); returns
        ``{files_written, bytes_written}``."""
        ...


class TicketSigner(Protocol):
    """Signs short-lived terminal tickets verified by the execution gateway."""

    @property
    def available(self) -> bool: ...

    def sign(self, claims: dict[str, Any]) -> str: ...


@dataclass(frozen=True, slots=True)
class RenderedTerraform:
    """Deterministic HCL for one architecture graph, ready to copy into a sandbox."""

    files: dict[str, str]
    #: What was rendered, for the README and the audit detail ("version 12", "proposal prp_…").
    label: str
    diagnostics: int = 0


class TerraformSource(Protocol):
    """Renders an architecture to Terraform (the terraform module, through an adapter)."""

    async def render(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        version_id: UUID | None = None,
        proposal_id: UUID | None = None,
    ) -> RenderedTerraform | None:
        """A version, a proposal's resulting graph, or (neither) the live head. ``None``: not found."""
        ...
