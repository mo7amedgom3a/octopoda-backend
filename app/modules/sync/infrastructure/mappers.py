"""ORM <-> domain mappers for sync. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.sync.domain import entities as e
from app.modules.sync.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.AdapterRegistration: m.AdapterRegistrationRow,
    e.AdapterState: m.AdapterStateRow,
    e.SyncAttempt: m.SyncAttemptRow,
    e.QuarantineItem: m.QuarantineItemRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
