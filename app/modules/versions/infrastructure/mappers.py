"""ORM <-> domain mappers for versions. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.versions.domain import entities as e
from app.modules.versions.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.Version: m.VersionRow,
    e.VersionEvidence: m.VersionEvidenceRow,
    e.ShareLink: m.ShareLinkRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
