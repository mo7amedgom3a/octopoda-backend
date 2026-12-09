"""Protocols this module needs from other modules (implemented in ``adapters/``).

Everything here is a neutral DTO: no ORM row, no other module's dataclass. The adapters translate
``TerraformPort``, ``VersionSnapshots``, ``CostPort`` and ``ProjectsFacade`` into these shapes, so
the evidence application never imports another module.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from app.shared.vocabulary import Provider


@dataclass(frozen=True, slots=True)
class ArchitectureScope:
    project_id: UUID
    provider: Provider
    region: str


@dataclass(frozen=True, slots=True)
class RenderedModule:
    files: dict[str, str]
    addresses: dict[str, UUID]
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VersionComponent:
    id: UUID
    handle: str
    name: str
    kind: str
    parent_id: UUID | None = None
    owner_id: UUID | None = None
    overrides: dict[str, Any] = field(default_factory=dict)
    source_addresses: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VersionConnection:
    id: UUID
    from_id: UUID
    to_id: UUID
    intent: str
    config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class VersionGraph:
    version_id: UUID
    architecture_id: UUID
    graph_revision: int
    graph_hash: str
    components: tuple[VersionComponent, ...]
    connections: tuple[VersionConnection, ...]


@dataclass(frozen=True, slots=True)
class PricedLine:
    service_id: str
    label: str
    category: str
    monthly_micros: int
    quantity: Decimal
    unit: str
    unit_price: Decimal
    formula: str
    is_hidden: bool
    hint: str | None
    sku: str | None
    rule: str | None


@dataclass(frozen=True, slots=True)
class UnpricedService:
    service_id: str
    type_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class PricedEstimate:
    lines: tuple[PricedLine, ...]
    unpriced: tuple[UnpricedService, ...]
    assumptions: tuple[str, ...]
    currency: str
    region: str
    profile: str
    price_book_version: str
    price_date: date
    hidden_total_micros: int
    hints: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SandboxCommand:
    id: str
    argv: tuple[str, ...]
    cwd: str = ""
    env: tuple[str, ...] = ()
    timeout_seconds: int = 120

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "env": list(self.env),
            "timeout_seconds": self.timeout_seconds,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "SandboxCommand":
        return cls(
            id=str(data["id"]),
            argv=tuple(str(item) for item in data.get("argv", ())),
            cwd=str(data.get("cwd") or ""),
            env=tuple(str(item) for item in data.get("env", ())),
            timeout_seconds=int(data.get("timeout_seconds", 120)),
        )


@dataclass(frozen=True, slots=True)
class CommandResult:
    id: str
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "timed_out": self.timed_out,
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "CommandResult":
        return cls(
            id=str(data["id"]),
            exit_code=int(data.get("exit_code", 0)),
            stdout=str(data.get("stdout") or ""),
            stderr=str(data.get("stderr") or ""),
            timed_out=bool(data.get("timed_out", False)),
            duration_ms=int(data.get("duration_ms", 0)),
        )


@dataclass(frozen=True, slots=True)
class SandboxResult:
    commands: tuple[CommandResult, ...]
    workspace_id: str | None = None
    node_id: str | None = None
    runtime: str | None = None
    error: str | None = None

    def command(self, command_id: str) -> CommandResult | None:
        return next((result for result in self.commands if result.id == command_id), None)

    def to_payload(self) -> dict[str, Any]:
        return {
            "commands": [command.to_payload() for command in self.commands],
            "workspace_id": self.workspace_id,
            "node_id": self.node_id,
            "runtime": self.runtime,
            "error": self.error,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "SandboxResult":
        return cls(
            commands=tuple(CommandResult.from_payload(item) for item in (data.get("commands") or ())),
            workspace_id=data.get("workspace_id"),
            node_id=data.get("node_id"),
            runtime=data.get("runtime"),
            error=data.get("error"),
        )


@dataclass(frozen=True, slots=True)
class ScanPlan:
    """What the runner hands to a sandbox (JSON-safe; also the Temporal payload)."""

    run_id: str
    workspace_id: str
    org_id: str
    architecture_id: str
    project_id: str
    version_id: str
    graph_revision: int
    observed_at: str
    sandbox_backend: str
    files: dict[str, str]
    commands: tuple[SandboxCommand, ...]
    addresses: dict[str, str]
    source_addresses: dict[str, str]
    #: The sandbox image: ``scanner`` (HCL tools, no providers) or ``workbench`` (also an offline
    #: provider mirror, so ``init``/``validate``/``plan`` run). Remote backends honour it.
    image_key: str = "scanner"

    def to_payload(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "workspace_id": self.workspace_id,
            "org_id": self.org_id,
            "architecture_id": self.architecture_id,
            "project_id": self.project_id,
            "version_id": self.version_id,
            "graph_revision": self.graph_revision,
            "observed_at": self.observed_at,
            "sandbox_backend": self.sandbox_backend,
            "files": dict(self.files),
            "commands": [command.to_payload() for command in self.commands],
            "addresses": dict(self.addresses),
            "source_addresses": dict(self.source_addresses),
            "image_key": self.image_key,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "ScanPlan":
        return cls(
            run_id=str(data["run_id"]),
            workspace_id=str(data.get("workspace_id", "")),
            org_id=str(data["org_id"]),
            architecture_id=str(data["architecture_id"]),
            project_id=str(data["project_id"]),
            version_id=str(data["version_id"]),
            graph_revision=int(data.get("graph_revision", 0)),
            observed_at=str(data["observed_at"]),
            sandbox_backend=str(data.get("sandbox_backend", "local")),
            files={str(key): str(value) for key, value in (data.get("files") or {}).items()},
            commands=tuple(SandboxCommand.from_payload(item) for item in (data.get("commands") or ())),
            addresses={str(key): str(value) for key, value in (data.get("addresses") or {}).items()},
            source_addresses={
                str(key): str(value) for key, value in (data.get("source_addresses") or {}).items()
            },
            image_key=str(data.get("image_key") or "scanner"),
        )


class HclRenderer(Protocol):
    async def render(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID
    ) -> RenderedModule | None: ...


class VersionGraphSource(Protocol):
    async def snapshot(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID
    ) -> VersionGraph | None: ...


@dataclass(frozen=True, slots=True)
class VersionRef:
    id: UUID
    seq: int
    label: str


class VersionResolver(Protocol):
    """``ver_…`` / ``3`` / ``v3`` → a version of this architecture, or ``None``."""

    async def resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionRef | None: ...


@dataclass(frozen=True, slots=True)
class VersionHead:
    """An architecture's newest version and the subjects it contains (auto-scan sweeper)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    version_id: UUID
    seq: int
    created_at: datetime
    component_ids: frozenset[UUID] = frozenset()
    connection_ids: frozenset[UUID] = frozenset()


class VersionHeadSource(Protocol):
    """Cross-tenant, background only: newest versions created in ``(after, before]``."""

    async def quiet_heads(
        self, *, created_after: datetime, created_before: datetime, limit: int
    ) -> list[VersionHead]: ...


class Pricer(Protocol):
    async def estimate(self, graph: VersionGraph, *, provider: Provider, region: str) -> PricedEstimate: ...


@dataclass(frozen=True, slots=True)
class ProposalRefDTO:
    proposal_id: UUID
    change_set_id: UUID


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    name: str
    uri: str
    key: str
    sha256: str
    size_bytes: int


class ArtifactStore(Protocol):
    """Store sanitized raw tool output; local or R2/S3. Remote objects use short-lived URLs."""

    async def put(self, key: str, data: bytes, *, content_type: str = "application/json") -> ArtifactRef: ...

    async def read(self, ref: ArtifactRef) -> bytes | None: ...

    async def signed_url(self, ref: ArtifactRef, *, ttl_seconds: int) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ProposalGraph:
    proposal_id: UUID
    architecture_id: UUID
    base_revision: int
    graph: VersionGraph


class ProposalGraphSource(Protocol):
    """Current graph + a proposal's dry-run graph, for impact pricing."""

    async def current(self, org_id: UUID, architecture_id: UUID) -> VersionGraph | None: ...

    async def preview(self, org_id: UUID, proposal_id: UUID) -> ProposalGraph | None: ...


class FixProposer(Protocol):
    """Create a warehouse proposal from a finding fix; never write the graph."""

    async def propose_fix(
        self,
        actor: Any,
        org_id: UUID,
        architecture_id: UUID,
        *,
        title: str,
        rationale: str | None,
        ops: list[dict[str, Any]],
    ) -> ProposalRefDTO | None: ...


class ArchitectureReader(Protocol):
    async def scope(self, org_id: UUID, architecture_id: UUID) -> ArchitectureScope | None: ...


class SandboxRunner(Protocol):
    async def run(self, plan: ScanPlan) -> SandboxResult: ...
