"""FastAPI APIRouter for layout: one document per architecture/view (and optionally per user).

LWW by design: the last `PUT` wins and its `revision` is the one the client just wrote. A layout
change never bumps the graph revision — that is the whole point of the module (I6).
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import ArchitectureContext, LayoutServiceDep
from app.core.ids import IdPrefix, encode
from app.modules.layout.api import schemas
from app.modules.layout.application.dto import LayoutScope, LayoutView

router = APIRouter(tags=["layout"])

ViewParam = Annotated[str, Query(max_length=64, description="Named view (default: 'default')")]
MineParam = Annotated[bool, Query(description="Read/write the caller's own layout")]


@router.get(
    "/architectures/{architecture}/layout",
    response_model=schemas.LayoutOut,
    response_model_by_alias=True,
    summary="Read a layout (shared by default; ?mine=true returns the caller's own)",
)
async def get_layout(
    resolved: ArchitectureContext,
    service: LayoutServiceDep,
    *,
    view: ViewParam = "default",
    mine: MineParam = False,
) -> schemas.LayoutOut:
    found = await service.read_layout(resolved.actor, _scope(resolved), view_id=view, mine=mine)
    return _layout(found)


@router.put(
    "/architectures/{architecture}/layout",
    response_model=schemas.LayoutOut,
    response_model_by_alias=True,
    summary="Save a layout (last write wins; no graph revision, no version)",
)
async def put_layout(
    body: schemas.PutLayoutIn,
    resolved: ArchitectureContext,
    service: LayoutServiceDep,
    *,
    view: ViewParam = "default",
    mine: MineParam = False,
) -> schemas.LayoutOut:
    saved = await service.save_layout(
        resolved.actor,
        _scope(resolved),
        view_id=view,
        mine=mine,
        lens=body.lens,
        viewport=body.viewport,
        nodes=body.nodes,
        edges=body.edges,
        hidden=body.hidden,
    )
    return _layout(saved)


# --- helpers ----------------------------------------------------------------------------------


def _scope(resolved: ArchitectureContext) -> LayoutScope:
    return LayoutScope(
        org_id=resolved.actor.org_id,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
    )


def _layout(view: LayoutView) -> schemas.LayoutOut:
    document = view.document
    return schemas.LayoutOut(
        architecture_id=encode(IdPrefix.ARCHITECTURE, document.architecture_id),
        view_id=document.view_id,
        user_id=str(document.user_id) if document.user_id is not None else None,
        shared=view.shared,
        lens=document.lens,
        revision=document.revision,
        viewport=document.viewport,
        nodes=document.nodes,
        edges=document.edges,
        hidden=list(document.hidden),
        updated_at=document.updated_at,
    )
