"""Protocols this module needs from other modules (implemented in ``adapters/``).

- :class:`ArchitectureGraphSource`: a stored architecture's components and connections, read
  through the warehouse's inbound port. Ids arrive already rendered as public ids
  (``cmp_…``/``edg_…``) so estimate lines can point straight at canvas nodes.
- :class:`ScenarioProposer`: turns a cost scenario's config levers into a warehouse proposal (a
  person still accepts it; cost never writes the graph).
- :class:`PriceListSource`: a provider's public price list, streamed row by row (AWS Price List
  bulk CSV today). Implemented in ``infrastructure/aws_pricing.py``.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class GraphNodeDTO:
    id: str
    handle: str
    name: str
    kind: str  # Terraform type key
    parent_id: str | None
    owner_id: str | None
    config: dict[str, Any] = field(default_factory=dict)  # overrides ← injected
    lifecycle: str = "active"


@dataclass(frozen=True, slots=True)
class GraphEdgeDTO:
    id: str
    from_id: str
    to_id: str
    intent: str
    config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ArchitectureGraphDTO:
    revision: int
    nodes: tuple[GraphNodeDTO, ...]
    edges: tuple[GraphEdgeDTO, ...]


class ArchitectureGraphSource(Protocol):
    async def load(self, org_id: UUID, architecture_id: UUID) -> ArchitectureGraphDTO | None: ...


@dataclass(frozen=True, slots=True)
class ProposalRefDTO:
    proposal_id: UUID
    change_set_id: UUID


class ScenarioProposer(Protocol):
    async def propose(
        self,
        actor: Any,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str,
        ops: list[dict[str, Any]],
    ) -> ProposalRefDTO | None: ...


@dataclass(frozen=True, slots=True)
class OfferFile:
    """One published price file: an offer (``AmazonEC2``) for one region at one version."""

    offer: str
    region: str
    version: str  # e.g. '20261125185832', changes whenever AWS republishes
    url: str
    published_at: str | None = None


class PriceListSource(Protocol):
    async def locate(self, offer: str, region: str) -> OfferFile | None:
        """The current file for ``offer`` in ``region``; ``None`` if the offer is not sold there."""

    def rows(self, file: OfferFile) -> AsyncIterator[dict[str, str]]:
        """Stream the file's on-demand price rows as ``{column: value}`` dicts."""
