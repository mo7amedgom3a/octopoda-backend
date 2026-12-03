"""Public contract of the cost module: ``CostPort`` + the shapes other modules may import.

Callers (agents, mcp, evidence, warehouse proposal impact) depend on this file only. The input and
output types are plain frozen value objects with no ORM or framework types.
"""

from collections.abc import Mapping
from typing import Any, Protocol
from uuid import UUID

from app.modules.cost.domain.estimate import CostEstimate, CostLine, Unpriced
from app.modules.cost.domain.inputs import ConnectionSpec, CostInput, ServiceSpec
from app.modules.cost.domain.value_objects import CostCategory, UsageProfileName
from app.shared.authz import ActorContext
from app.shared.vocabulary import Provider


class CostPort(Protocol):
    async def estimate(self, data: CostInput) -> CostEstimate:
        """Price a plain list of services (+ optional connections)."""

    async def estimate_architecture(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        provider: Provider,
        region: str,
        profile: UsageProfileName = UsageProfileName.GROWTH,
        usage_overrides: Mapping[str, Any] | None = None,
        service_usage: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> CostEstimate:
        """Price a stored architecture's live graph."""


class PricedRegions(Protocol):
    """Which regions have prices loaded (``None``: the provider is not priced at all)."""

    async def priced_regions(self, provider: Provider) -> frozenset[str] | None: ...


__all__ = [
    "ConnectionSpec",
    "CostCategory",
    "CostEstimate",
    "CostInput",
    "CostLine",
    "CostPort",
    "PricedRegions",
    "ServiceSpec",
    "Unpriced",
    "UsageProfileName",
]
