"""Cross-module Sync Health reporting contract.

Adapters (DSL saves, Terraform import/export, scanners, cost, MCP, agents) report each attempt so
``sync`` can answer "is this project current?". Modules may not import each other, so the report
shape and the ``SyncReporter`` protocol live in the shared kernel; the ``sync`` module implements
it and the composition root injects it. Pure data — no I/O.

``component`` must be a registered adapter manifest (``app/modules/sync/manifests``); an unknown
component is rejected by the sync module, never silently accepted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from app.shared.ids import new_id


class SyncComponent(StrEnum):
    """Registered adapter components (one manifest each)."""

    DSL = "dsl"
    TERRAFORM_IMPORT = "terraform-import"
    TERRAFORM_EXPORT = "terraform-export"
    SCANNERS = "scanners"
    COST = "cost"
    MCP = "mcp"
    AGENTS = "agents"
    GITHUB = "github"


class SyncOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class SyncStart:
    org_id: UUID
    project_id: UUID
    component: SyncComponent
    trigger: str  # 'manual.upload', 'dsl.save', 'scan.run', …
    architecture_id: UUID | None = None
    #: Same (org, component, key) returns the existing attempt instead of a new one.
    idempotency_key: str | None = None


@dataclass(frozen=True, slots=True)
class SyncFinish:
    outcome: SyncOutcome
    #: A success with warnings is ``degraded``, never ``healthy`` (no silent success).
    warnings: tuple[str, ...] = ()
    #: ``{"supported": n, "generic": n, "total": n}`` for imports.
    coverage: dict[str, int] | None = None
    #: ``{"code": "...", "message": "..."}`` — safe text only.
    error: dict[str, Any] | None = None
    change_set_id: UUID | None = None
    evidence_ids: tuple[UUID, ...] = field(default_factory=tuple)


class SyncReporter(Protocol):
    """Record attempts in the caller's transaction. ``start`` returns the attempt id."""

    async def start(self, attempt: SyncStart) -> UUID: ...

    async def finish(self, org_id: UUID, attempt_id: UUID, result: SyncFinish) -> None: ...

    async def finish_by_key(
        self, org_id: UUID, component: SyncComponent, idempotency_key: str, result: SyncFinish
    ) -> None:
        """Finish the attempt started with this key (a job runner that only knows the job id)."""
        ...

    async def record(self, attempt: SyncStart, result: SyncFinish) -> UUID:
        """``start`` + ``finish`` for synchronous adapters (a DSL save)."""
        ...


class NullSyncReporter:
    """Default for code paths and tests that are not wired to the sync module."""

    async def start(self, attempt: SyncStart) -> UUID:
        return new_id()

    async def finish(self, org_id: UUID, attempt_id: UUID, result: SyncFinish) -> None:
        return None

    async def finish_by_key(
        self, org_id: UUID, component: SyncComponent, idempotency_key: str, result: SyncFinish
    ) -> None:
        return None

    async def record(self, attempt: SyncStart, result: SyncFinish) -> UUID:
        return await self.start(attempt)


__all__ = [
    "NullSyncReporter",
    "SyncComponent",
    "SyncFinish",
    "SyncOutcome",
    "SyncReporter",
    "SyncStart",
]
