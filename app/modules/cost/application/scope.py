"""The working state of one estimate: price lookups, emitted lines, gaps and assumptions.

Handlers and hidden-cost rules never build ``CostLine`` by hand: ``PricingScope.charge`` looks up the
SKU, applies its tiers, writes a readable formula, and records an ``Unpriced`` entry instead of a
silent $0 when the price is missing.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

from app.modules.cost.application.graph_context import GraphContext
from app.modules.cost.application.usage import PROFILES, Usage, resolve_usage
from app.modules.cost.domain.estimate import CostLine, Unpriced
from app.modules.cost.domain.inputs import ConnectionSpec, ServiceSpec
from app.modules.cost.domain.pricing import first_rate, tiered_cost
from app.modules.cost.domain.repositories import PriceBook
from app.modules.cost.domain.value_objects import CostCategory, to_micros


def fmt_qty(value: Decimal) -> str:
    normalized = value.quantize(Decimal("0.01")).normalize() if value % 1 else value.quantize(Decimal(1))
    return f"{normalized:,}"


def fmt_rate(value: Decimal) -> str:
    return f"${value.normalize():f}"


@dataclass
class PricingScope:
    book: PriceBook
    graph: GraphContext
    lines: list[CostLine] = field(default_factory=list)
    unpriced: list[Unpriced] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    _usage_cache: dict[str, Usage] = field(default_factory=dict)

    # --- usage --------------------------------------------------------------------------------

    def usage(self, service: ServiceSpec) -> Usage:
        cached = self._usage_cache.get(service.id)
        if cached is None:
            data = self.graph.input
            cached = resolve_usage(PROFILES[data.profile], data.usage_overrides, service.usage)
            self._usage_cache[service.id] = cached
        return cached

    def edge_gb(self, conn: ConnectionSpec) -> Decimal:
        """Data on a connection: its own ``gbPerMonth``, else the source service's ``edge_gb``."""
        if conn.gb_per_month is not None:
            return conn.gb_per_month
        source = self.graph.get(conn.from_id)
        gb = self.usage(source).dec("edge_gb") if source else Decimal(0)
        self.assume(
            f"Connections without gbPerMonth carry {fmt_qty(gb)} GB/month (profile edge_gb); "
            "set gbPerMonth on a connection to refine network costs."
        )
        return gb

    # --- recording ----------------------------------------------------------------------------

    def assume(self, text: str) -> None:
        self.assumptions.append(text)

    def gap(self, service: ServiceSpec, reason: str) -> None:
        self.unpriced.append(Unpriced(service_id=service.id, type_key=service.type_key, reason=reason))

    def note(
        self,
        service: ServiceSpec,
        label: str,
        category: CostCategory,
        *,
        hint: str,
        rule: str,
    ) -> None:
        """A $0 advisory line (an idle resource, a cheaper alternative)."""
        self.lines.append(
            CostLine(
                service_id=service.id,
                label=label,
                category=category,
                monthly_micros=0,
                is_hidden=True,
                hint=hint,
                rule=rule,
            )
        )

    # --- pricing ------------------------------------------------------------------------------

    def charge(
        self,
        service: ServiceSpec,
        *,
        label: str,
        category: CostCategory,
        service_code: str,
        sku_code: str,
        quantity: Decimal,
        multiplier: Decimal = Decimal(1),
        region: str | None = None,
        hidden: bool = False,
        hint: str | None = None,
        rule: str | None = None,
        explain: Callable[[str], str] | None = None,
    ) -> CostLine | None:
        """Price ``quantity`` units of one SKU (x ``multiplier``, e.g. instance count).

        Returns ``None`` (and records a gap) when the SKU is not in the price book.
        """
        where = region or self.graph.region_of(service)
        sku = self.book.get(service_code, where, sku_code)
        if sku is None:
            self.gap(service, f"No price for {service_code}/{sku_code} in {where}")
            return None
        usd = tiered_cost(quantity, sku.tiers) * multiplier
        rate = first_rate(sku.tiers) if len(sku.tiers) == 1 else usd / quantity if quantity else Decimal(0)
        tiered = len(sku.tiers) > 1
        formula = (
            f"{fmt_qty(quantity)} {sku.billing_unit} x {fmt_rate(first_rate(sku.tiers))}/{sku.billing_unit}"
        )
        if tiered:
            formula = (
                f"{fmt_qty(quantity)} {sku.billing_unit}, tiered (from {fmt_rate(first_rate(sku.tiers))})"
            )
        if multiplier != 1:
            formula += f" x {fmt_qty(multiplier)}"
        if explain is not None:
            formula = explain(formula)
        line = CostLine(
            service_id=service.id,
            label=label,
            category=category,
            monthly_micros=to_micros(usd),
            quantity=quantity * multiplier,
            unit=sku.billing_unit,
            unit_price=rate,
            formula=formula,
            is_hidden=hidden,
            hint=hint,
            sku_code=f"{service_code}/{sku_code}",
            rule=rule,
        )
        self.lines.append(line)
        return line

    def charge_pooled(
        self,
        allocations: list[tuple[ServiceSpec, Decimal]],
        *,
        label: str,
        category: CostCategory,
        service_code: str,
        sku_code: str,
        region: str,
        hint: str | None = None,
        rule: str | None = None,
        free_allowance: Decimal = Decimal(0),
    ) -> None:
        """Price the *sum* of several services' quantities once (shared tiers and free allowance,
        e.g. internet egress), then split the cost pro rata into one line per service.

        ``free_allowance`` is subtracted from the pooled total before the tiers apply (AWS tiers
        egress "beyond the global free tier")."""
        total_qty = sum((qty for _, qty in allocations), Decimal(0))
        if total_qty <= 0:
            return
        sku = self.book.get(service_code, region, sku_code)
        if sku is None:
            for service, _ in allocations:
                self.gap(service, f"No price for {service_code}/{sku_code} in {region}")
            return
        total_usd = tiered_cost(max(Decimal(0), total_qty - free_allowance), sku.tiers)
        effective = total_usd / total_qty
        for service, qty in allocations:
            if qty <= 0:
                continue
            self.lines.append(
                CostLine(
                    service_id=service.id,
                    label=label,
                    category=category,
                    monthly_micros=to_micros(total_usd * qty / total_qty),
                    quantity=qty,
                    unit=sku.billing_unit,
                    unit_price=effective,
                    formula=(
                        f"{fmt_qty(qty)} of {fmt_qty(total_qty)} {sku.billing_unit} pooled"
                        + (f", {fmt_qty(free_allowance)} free" if free_allowance else "")
                        + ", tiered "
                        f"(effective {fmt_rate(effective.quantize(Decimal('0.0001')))}/{sku.billing_unit})"
                    ),
                    is_hidden=True,
                    hint=hint,
                    sku_code=f"{service_code}/{sku_code}",
                    rule=rule,
                )
            )
