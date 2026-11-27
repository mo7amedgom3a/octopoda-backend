"""ORM <-> domain mappers for audit. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.audit.domain import entities as e
from app.modules.audit.infrastructure import models as m

ROW_FOR: dict[type, type] = {e.AuditEvent: m.AuditEventRow}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
