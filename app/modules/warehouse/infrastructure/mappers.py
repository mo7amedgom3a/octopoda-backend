"""ORM <-> domain mappers for warehouse. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.warehouse.domain import entities as e
from app.modules.warehouse.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.GraphHead: m.GraphHeadRow,
    e.Component: m.ComponentRow,
    e.Connection: m.ConnectionRow,
    e.ComponentRevision: m.ComponentRevisionRow,
    e.ConnectionRevision: m.ConnectionRevisionRow,
    e.ProvenanceRecord: m.ProvenanceRow,
    e.RevisionEntry: m.RevisionRow,
    e.ChangeSet: m.ChangeSetRow,
    e.Proposal: m.ProposalRow,
    e.Conflict: m.ConflictRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
