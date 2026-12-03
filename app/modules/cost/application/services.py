"""Cost use cases: estimate a service list, estimate a stored architecture, sync rate cards."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from app.core.errors import ForbiddenError, NotFoundError
from app.modules.cost.application.engine import run_estimate
from app.modules.cost.application.errors import (
    ERROR_UNSUPPORTED_PROVIDER,
    CostInputError,
    PricesNotLoadedError,
    UnsupportedRegionError,
)
from app.modules.cost.application.rate_cards import RateCard
from app.modules.cost.domain.estimate import CostEstimate
from app.modules.cost.domain.inputs import ConnectionSpec, CostInput, ServiceSpec
from app.modules.cost.domain.repositories import SkuRepository
from app.modules.cost.domain.value_objects import UsageProfileName
from app.modules.cost.ports.outbound import ArchitectureGraphDTO, ArchitectureGraphSource
from app.shared.authz import ActorContext, Role, Scope, role_at_least
from app.shared.vocabulary import Intent, Provider

SUPPORTED_PROVIDERS = frozenset({Provider.AWS})
ERROR_NOT_FOUND = "OCTO_COST_404_ARCHITECTURE"
ERROR_FORBIDDEN = "OCTO_COST_403_FORBIDDEN"
_SKIPPED_LIFECYCLES = frozenset({"deleted"})


def require_read(actor: ActorContext, project_id: UUID) -> None:
    """Reading an architecture's estimate needs what reading its graph needs (incl. token pinning)."""
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
    if actor.role is not None:
        if not role_at_least(actor.role, Role.VIEWER):
            raise ForbiddenError("This action requires the viewer role or higher", code=ERROR_FORBIDDEN)
        return
    if not actor.has_scope(Scope.ARCH_READ):
        raise ForbiddenError("This action requires the arch:read scope", code=ERROR_FORBIDDEN)


def _gb(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _intent(value: str) -> Intent:
    try:
        return Intent(value)
    except ValueError:
        return Intent.ROUTES_TO


def graph_to_input(
    graph: ArchitectureGraphDTO,
    *,
    provider: Provider,
    region: str,
    profile: UsageProfileName,
    usage_overrides: Mapping[str, Any],
    service_usage: Mapping[str, Mapping[str, Any]],
) -> CostInput:
    """Warehouse graph → engine input. ``service_usage`` is keyed by component id *or* handle."""
    nodes = [n for n in graph.nodes if n.lifecycle not in _SKIPPED_LIFECYCLES]
    kept = {n.id for n in nodes}
    services = tuple(
        ServiceSpec(
            id=n.id,
            type_key=n.kind,
            name=n.name or n.handle,
            parent_id=n.parent_id if n.parent_id in kept else None,
            owner_id=n.owner_id if n.owner_id in kept else None,
            config=dict(n.config),
            usage=dict(service_usage.get(n.id) or service_usage.get(n.handle) or {}),
        )
        for n in nodes
    )
    connections = tuple(
        ConnectionSpec(
            id=e.id,
            from_id=e.from_id,
            to_id=e.to_id,
            intent=_intent(e.intent),
            gb_per_month=_gb(e.config.get("gbPerMonth", e.config.get("gb_per_month"))),
        )
        for e in graph.edges
        if e.from_id in kept and e.to_id in kept
    )
    return CostInput(
        services=services,
        connections=connections,
        default_region=region,
        provider=provider,
        profile=profile,
        usage_overrides=dict(usage_overrides),
    )


@dataclass(frozen=True, slots=True)
class SyncReport:
    cards: int
    skus: int


class CostService:
    """Implements ``CostPort``."""

    def __init__(self, skus: SkuRepository, graphs: ArchitectureGraphSource | None = None) -> None:
        self._skus = skus
        self._graphs = graphs

    async def estimate(self, data: CostInput) -> CostEstimate:
        if data.provider not in SUPPORTED_PROVIDERS:
            raise CostInputError(
                f"Provider '{data.provider.value}' is not priced yet (supported: aws)",
                code=ERROR_UNSUPPORTED_PROVIDER,
                paths=["provider"],
            )
        regions = {data.default_region} | {s.region for s in data.services if s.region}
        book = await self._skus.load_book(data.provider, regions)
        missing = regions - book.regions()
        if missing:
            known = await self._skus.known_regions(data.provider)
            if not known:
                raise PricesNotLoadedError(data.provider.value)
            raise UnsupportedRegionError(missing, known)
        return run_estimate(data, book)

    async def priced_regions(self, provider: Provider) -> frozenset[str] | None:
        """``PricedRegions``: ``None`` for a provider that is not priced at all."""
        if provider not in SUPPORTED_PROVIDERS:
            return None
        return await self._skus.known_regions(provider)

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
        require_read(actor, project_id)
        if self._graphs is None:
            raise RuntimeError("CostService was built without an ArchitectureGraphSource")
        graph = await self._graphs.load(org_id, architecture_id)
        if graph is None:
            raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
        if not graph.nodes:
            raise CostInputError("The architecture has no components to price")
        data = graph_to_input(
            graph,
            provider=provider,
            region=region,
            profile=profile,
            usage_overrides=usage_overrides or {},
            service_usage=service_usage or {},
        )
        return await self.estimate(data)

    async def sync_rate_cards(self, cards: Sequence[RateCard]) -> SyncReport:
        """Upsert every card's SKUs and record where they came from (idempotent)."""
        total = 0
        for card in cards:
            total += await self._skus.upsert(card.skus)
            await self._skus.record_source(card.source)
        return SyncReport(cards=len(cards), skus=total)
