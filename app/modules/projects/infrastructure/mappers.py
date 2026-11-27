"""ORM <-> domain mappers for projects. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.projects.domain import entities as e
from app.modules.projects.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.Project: m.ProjectRow,
    e.Architecture: m.ArchitectureRow,
    e.ArchitectureTarget: m.ArchitectureTargetRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
