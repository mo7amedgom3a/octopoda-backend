"""ORM <-> domain mappers for execution. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.execution.domain import entities as e
from app.modules.execution.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.Workspace: m.WorkspaceRow,
    e.TerminalTicket: m.TerminalTicketRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
