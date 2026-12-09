"""ORM <-> domain mappers for terraform. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.terraform.domain import entities as e
from app.modules.terraform.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.ImportJob: m.ImportJobRow,
    e.ExportJob: m.ExportJobRow,
    e.TerraformPlan: m.TerraformPlanRow,
    e.FileOwnership: m.FileOwnershipRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
