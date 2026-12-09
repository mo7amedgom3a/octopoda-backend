"""Protocols this module needs from other modules (implemented in ``adapters/``).

The import contract only lets ``adapters/`` touch another module's ``ports.inbound``, so this module
keeps its own transport shapes and adapters translate:

- :class:`CatalogKinds` — the catalog facts the importer and exporter need (parent ``via``,
  companions, allowed edge intents/actions, the input schema).
- :class:`WarehouseProposals` — propose a change set, read the head revision, resolve a proposal.
- :class:`VersionSnapshots` — the version manifest + its immutable revision documents (export).
- :class:`ArtifactStore` — write and sign a bundle.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class ParentRuleDTO:
    """``allowed_parents`` with ``via``: the child attribute that references the parent kind."""

    kind: str
    via: str | None
    required: bool = False


@dataclass(frozen=True, slots=True)
class EdgeRuleDTO:
    """An outbound connection the catalog allows, with its IAM actions and compile kinds."""

    kind: str
    intents: tuple[str, ...]
    actions: tuple[str, ...]
    compiles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class KindRule:
    """One catalog kind reduced to what an importer/exporter decides from."""

    type_key: str
    canonical_kind: str | None
    parents: tuple[ParentRuleDTO, ...] = ()
    companions: tuple[str, ...] = ()
    connections: tuple[EdgeRuleDTO, ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)
    required_attrs: tuple[str, ...] = ()
    #: Full input JSON Schema (None for list-style lookups; the importer always asks for it).
    schema: dict[str, Any] | None = None


class CatalogKinds(Protocol):
    """``CatalogPort.get_kind`` behind a per-run cache (one call per distinct type)."""

    async def get(self, type_key: str) -> KindRule | None: ...

    async def many(self, type_keys: Iterable[str]) -> Mapping[str, KindRule | None]: ...


@dataclass(frozen=True, slots=True)
class ProposalRefDTO:
    proposal_id: UUID
    change_set_id: UUID
    status: str


class WarehouseProposals(Protocol):
    """The warehouse's inbound port, narrowed to the calls this module makes."""

    async def head_revision(self, org_id: UUID, architecture_id: UUID) -> int | None: ...

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str | None,
        ops: list[dict[str, Any]],
    ) -> ProposalRefDTO | None: ...

    async def proposal_for_change_set(self, org_id: UUID, change_set_id: UUID) -> ProposalRefDTO | None: ...

    async def head_snapshot(self, org_id: UUID, architecture_id: UUID) -> "VersionSnapshot | None":
        """The live head as documents (with ``sourceRefs``/``injected``), for reconcile."""
        ...


@dataclass(frozen=True, slots=True)
class RevisionDocument:
    """One immutable component/connection revision as the warehouse stored it."""

    revision_id: UUID
    subject_id: UUID
    subject_type: str  # 'component' | 'connection'
    document: dict[str, Any]


@dataclass(frozen=True, slots=True)
class VersionSnapshot:
    """A version and the documents it points at (the exporter never reads the live graph)."""

    version_id: UUID
    architecture_id: UUID
    seq: int
    label: str
    graph_revision: int
    graph_hash: str
    status: str
    parent_version_id: UUID | None
    components: Sequence[RevisionDocument]
    connections: Sequence[RevisionDocument]


class DraftGraphs(Protocol):
    """Graphs that are not versions yet: the live head, or what a proposal would produce."""

    async def head(self, org_id: UUID, architecture_id: UUID) -> VersionSnapshot | None: ...

    async def proposal(self, org_id: UUID, proposal_id: UUID) -> VersionSnapshot | None: ...

    async def ops(
        self, org_id: UUID, architecture_id: UUID, ops: Sequence[dict[str, Any]]
    ) -> VersionSnapshot | None:
        """The graph ``ops`` would produce on the head (``None`` = they do not validate)."""


class VersionSnapshots(Protocol):
    async def snapshot(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID
    ) -> VersionSnapshot | None: ...


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    uri: str  # 's3://bucket/key' | 'file:///abs/path'
    key: str
    size_bytes: int
    sha256: str


class ArtifactStore(Protocol):
    """Write an export bundle/plan and hand back a short-lived URL (None when it must be streamed)."""

    @property
    def remote(self) -> bool:
        """True when objects leave the process (S3), i.e. ``plan_uri`` can be persisted."""
        ...

    async def put(self, key: str, data: bytes, *, content_type: str = "application/zip") -> ArtifactRef: ...

    async def put_json(self, key: str, payload: dict[str, Any]) -> ArtifactRef: ...

    async def read_json(self, uri: str) -> dict[str, Any] | None: ...

    async def read(self, uri: str) -> bytes | None: ...

    async def signed_url(self, ref: ArtifactRef, *, ttl_seconds: int) -> str | None: ...


class JobLogs(Protocol):
    """The import progress log, derived from the outbox (no new table)."""

    async def progress(
        self, org_id: UUID, job_id: UUID, *, after: tuple[Any, UUID] | None, limit: int
    ) -> list[dict[str, Any]]: ...


__all__ = [
    "ArtifactRef",
    "ArtifactStore",
    "CatalogKinds",
    "EdgeRuleDTO",
    "JobLogs",
    "KindRule",
    "ParentRuleDTO",
    "ProposalRefDTO",
    "RevisionDocument",
    "VersionSnapshot",
    "VersionSnapshots",
    "WarehouseProposals",
]
