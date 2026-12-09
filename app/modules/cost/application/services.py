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
from app.modules.cost.application.scenario import (
    DEFAULT_RANGE,
    DEFAULT_TORNADO,
    GLOBAL,
    ScenarioRequest,
    ScenarioResult,
    apply_scenario,
    run_scenario,
)
from app.modules.cost.application.scenario_changes import (
    AppliedScenario,
    ScenarioChanges,
    resolve_changes,
    resolve_service,
)
from app.modules.cost.domain.estimate import CostEstimate
from app.modules.cost.domain.inputs import ConnectionSpec, CostInput, ServiceSpec, UsageAssumptions
from app.modules.cost.domain.repositories import PriceBook, SkuRepository, UsageAssumptionRepository
from app.modules.cost.domain.value_objects import UsageProfileName
from app.modules.cost.ports.outbound import ArchitectureGraphDTO, ArchitectureGraphSource, ScenarioProposer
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


def require_write(actor: ActorContext, project_id: UUID) -> None:
    """Applying a scenario saves assumptions and proposes a change: an engineer's action."""
    require_read(actor, project_id)
    if actor.role is not None:
        if not role_at_least(actor.role, Role.ENGINEER):
            raise ForbiddenError("This action requires the engineer role or higher", code=ERROR_FORBIDDEN)
        return
    if not actor.has_scope(Scope.ARCH_WRITE):
        raise ForbiddenError("This action requires the arch:write scope", code=ERROR_FORBIDDEN)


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
            handle=n.handle,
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

    def __init__(
        self,
        skus: SkuRepository,
        graphs: ArchitectureGraphSource | None = None,
        *,
        assumptions: UsageAssumptionRepository | None = None,
        proposer: ScenarioProposer | None = None,
    ) -> None:
        self._skus = skus
        self._graphs = graphs
        self._assumptions = assumptions
        self._proposer = proposer

    async def estimate(self, data: CostInput) -> CostEstimate:
        return run_estimate(data, await self._book(data))

    async def _book(self, data: CostInput) -> PriceBook:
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
        return book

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
        profile: UsageProfileName | None = None,
        usage_overrides: Mapping[str, Any] | None = None,
        service_usage: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> CostEstimate:
        """Price the live graph with the saved usage assumptions; request values win over them."""
        require_read(actor, project_id)
        _, data = await self._architecture_input(
            org_id,
            architecture_id,
            provider=provider,
            region=region,
            profile=profile,
            usage_overrides=usage_overrides,
            service_usage=service_usage,
        )
        return await self.estimate(data)

    async def usage_assumptions(self, architecture_id: UUID) -> UsageAssumptions | None:
        """The saved assumptions (``None`` when nothing was applied yet); evidence prices with them."""
        if self._assumptions is None:
            return None
        return await self._assumptions.get(str(architecture_id))

    async def _architecture_input(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        provider: Provider,
        region: str,
        profile: UsageProfileName | None,
        usage_overrides: Mapping[str, Any] | None,
        service_usage: Mapping[str, Mapping[str, Any]] | None,
    ) -> tuple[ArchitectureGraphDTO, CostInput]:
        if self._graphs is None:
            raise RuntimeError("CostService was built without an ArchitectureGraphSource")
        graph = await self._graphs.load(org_id, architecture_id)
        if graph is None:
            raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
        if not graph.nodes:
            raise CostInputError("The architecture has no components to price")
        saved = await self.usage_assumptions(architecture_id)
        merged_usage: dict[str, dict[str, Any]] = {
            key: dict(value) for key, value in (saved.service_usage if saved else {}).items()
        }
        for key, value in (service_usage or {}).items():
            merged_usage[key] = {**merged_usage.get(key, {}), **dict(value)}
        data = graph_to_input(
            graph,
            provider=provider,
            region=region,
            profile=profile or (saved.profile if saved else UsageProfileName.GROWTH),
            usage_overrides={**(saved.usage_overrides if saved else {}), **dict(usage_overrides or {})},
            service_usage=merged_usage,
        )
        return graph, data

    # --- scenarios (what-if levers) -------------------------------------------------------------

    async def cost_scenario(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        provider: Provider,
        region: str,
        profile: UsageProfileName | None = None,
        changes: ScenarioChanges | None = None,
        sensitivity: Sequence[tuple[str, str]] = (),
        tornado: bool = False,
        tornado_limit: int = DEFAULT_TORNADO,
        include_range: bool = False,
        range_factors: tuple[Decimal, Decimal] = DEFAULT_RANGE,
    ) -> ScenarioResult:
        """Baseline vs the scenario's lever values, plus the requested analyses (nothing is saved)."""
        require_read(actor, project_id)
        graph, data = await self._architecture_input(
            org_id,
            architecture_id,
            provider=provider,
            region=region,
            profile=profile,
            usage_overrides=None,
            service_usage=None,
        )
        resolved = resolve_changes(graph, data, changes or ScenarioChanges())
        request = ScenarioRequest(
            service_levers=resolved.service_levers,
            global_levers=resolved.global_levers,
            sensitivity=tuple(
                (resolve_service(graph, service) if service else GLOBAL, key) for service, key in sensitivity
            ),
            tornado=tornado,
            tornado_limit=tornado_limit,
            range=include_range,
            range_factors=range_factors,
        )
        return run_scenario(data, await self._book(data), request)

    async def apply_scenario(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        provider: Provider,
        region: str,
        changes: ScenarioChanges,
        profile: UsageProfileName | None = None,
        title: str | None = None,
    ) -> AppliedScenario:
        """Usage levers are saved as the architecture's assumptions; config levers become a proposal."""
        require_write(actor, project_id)
        graph, data = await self._architecture_input(
            org_id,
            architecture_id,
            provider=provider,
            region=region,
            profile=profile,
            usage_overrides=None,
            service_usage=None,
        )
        resolved = resolve_changes(graph, data, changes)
        saved = False
        if resolved.usage_changed or profile is not None:
            if self._assumptions is None:
                raise RuntimeError("CostService was built without a UsageAssumptionRepository")
            current = await self.usage_assumptions(architecture_id)
            service_usage = {k: dict(v) for k, v in (current.service_usage if current else {}).items()}
            for service_id, values in resolved.usage_by_service.items():
                service_usage[service_id] = {**service_usage.get(service_id, {}), **values}
            await self._assumptions.save(
                str(org_id),
                UsageAssumptions(
                    architecture_id=str(architecture_id),
                    profile=data.profile,
                    usage_overrides={**data.usage_overrides, **resolved.global_levers},
                    service_usage=service_usage,
                ),
            )
            saved = True
        proposal = None
        if resolved.config_ops:
            if self._proposer is None:
                raise RuntimeError("CostService was built without a ScenarioProposer")
            before = run_estimate(data, await self._book(data))
            after = run_estimate(
                apply_scenario(data, resolved.service_levers, resolved.global_levers), await self._book(data)
            )
            delta = (after.total_micros - before.total_micros) / 1_000_000
            proposal = await self._proposer.propose(
                actor,
                org_id,
                architecture_id,
                base_revision=graph.revision,
                title=title or resolved.title(),
                rationale=f"Cost scenario: {delta:+,.2f} USD/month. " + "; ".join(resolved.summary()),
                ops=resolved.config_ops,
            )
        return AppliedScenario(assumptions_saved=saved, proposal=proposal)

    async def sync_rate_cards(self, cards: Sequence[RateCard]) -> SyncReport:
        """Upsert every card's SKUs and record where they came from (idempotent)."""
        total = 0
        for card in cards:
            total += await self._skus.upsert(card.skus)
            await self._skus.record_source(card.source)
        return SyncReport(cards=len(cards), skus=total)
