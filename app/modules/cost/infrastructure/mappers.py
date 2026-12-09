"""ORM <-> domain mappers for cost. Use ``to_entity(Entity, row)`` / ``to_values(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.cost.domain import entities as e
from app.modules.cost.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.Sku: m.SkuRow,
    e.PriceSource: m.PriceSourceRow,
    e.UsageAssumptionRecord: m.UsageAssumptionRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
