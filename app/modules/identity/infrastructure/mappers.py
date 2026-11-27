"""ORM <-> domain mappers for identity. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.identity.domain import entities as e
from app.modules.identity.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.Organization: m.OrganizationRow,
    e.User: m.UserRow,
    e.Membership: m.MembershipRow,
    e.Invitation: m.InvitationRow,
    e.ApiToken: m.ApiTokenRow,
    e.Entitlement: m.EntitlementRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]
