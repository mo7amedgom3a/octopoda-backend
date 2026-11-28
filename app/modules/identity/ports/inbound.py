"""Public contract of this module: facade Protocol + DTOs other modules may import.

Other modules (projects, warehouse, mcp, agents, audit) depend on this file only. Identity resolves
*who* the caller is and *which org* they are acting in; the owning module decides what they may do
with its own resources.
"""

from typing import Protocol
from uuid import UUID

from app.shared.authz import ActorContext, Principal, Role


class IdentityFacade(Protocol):
    """Narrow identity surface: principals in, resolved actor context out."""

    async def resolve_actor(self, principal: Principal, org_ref: str) -> ActorContext: ...

    async def get_membership_role(self, org_id: UUID, user_id: UUID) -> Role | None: ...
