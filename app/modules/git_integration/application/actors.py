"""Who a background git job acts as: a stored snapshot of the person who started it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.shared.authz import ActorContext, Role
from app.shared.vocabulary import ActorRef


def actor_snapshot(actor: ActorContext) -> dict[str, Any]:
    """What ``created_by`` keeps so the background runs act as this person (and no more)."""
    return {
        "actor": actor.actor.model_dump(mode="json", by_alias=True),
        "role": actor.role.value if actor.role is not None else None,
        "orgSlug": actor.org_slug,
        "scopes": sorted(actor.scopes),
        "projectIds": [str(item) for item in actor.project_ids] if actor.project_ids is not None else None,
    }


def actor_from(snapshot: dict[str, Any], org_id: UUID) -> ActorContext:
    role = snapshot.get("role")
    projects = snapshot.get("projectIds")
    return ActorContext(
        actor=ActorRef.model_validate(snapshot["actor"]),
        org_id=org_id,
        org_slug=str(snapshot.get("orgSlug") or ""),
        role=Role(role) if role else None,
        scopes=frozenset(snapshot.get("scopes") or ()),
        project_ids=[UUID(item) for item in projects] if projects is not None else None,
    )


__all__ = ["actor_from", "actor_snapshot"]
