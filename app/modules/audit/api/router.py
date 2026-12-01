"""Audit routes: owner/admin read of the org's append-only audit log."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AuditServiceDep, OrgContext
from app.modules.audit.api import schemas
from app.modules.audit.application.services import decode_project
from app.modules.audit.domain.repositories import AuditFilter

router = APIRouter(tags=["audit"])


@router.get(
    "/orgs/{org}/audit",
    response_model=schemas.AuditPageOut,
    response_model_by_alias=True,
    summary="Query the org audit log (owner/admin; newest first, cursor-paged)",
)
async def list_audit_events(  # noqa: PLR0917 - one parameter per filter
    ctx: OrgContext,
    service: AuditServiceDep,
    project_id: str | None = Query(default=None, alias="projectId"),
    actor: str | None = Query(default=None, max_length=64, description="Actor id (usr_…, tok_…)"),
    action: str | None = Query(default=None, max_length=64),
    subject_type: str | None = Query(default=None, alias="subjectType", max_length=32),
    subject_id: str | None = Query(default=None, alias="subjectId", max_length=64),
    since: Annotated[datetime | None, Query(alias="from")] = None,
    until: Annotated[datetime | None, Query(alias="to")] = None,
    cursor: str | None = Query(default=None, max_length=128),
    limit: int | None = Query(default=None, ge=1, le=100),
) -> schemas.AuditPageOut:
    page = await service.query(
        ctx,
        AuditFilter(
            project_id=decode_project(project_id),
            actor_id=actor,
            action=action,
            subject_type=subject_type,
            subject_id=subject_id,
            since=since,
            until=until,
        ),
        cursor=cursor,
        limit=limit,
    )
    return schemas.AuditPageOut(
        data=[schemas.AuditEventOut.of(event) for event in page.data], next_cursor=page.next_cursor
    )
