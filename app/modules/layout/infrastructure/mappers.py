"""ORM <-> domain mappers for layout. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.layout.domain import entities as e
from app.modules.layout.infrastructure import models as m

ROW_FOR: dict[type, type] = {e.LayoutDocument: m.LayoutRow}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
