"""FastAPI APIRouter for the catalog module (mounted under the API version prefix)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.errors import NotFoundError
from app.modules.catalog.api.dependencies import get_icon_queries
from app.modules.catalog.api.schemas import IconOut, IconPageOut
from app.modules.catalog.application.queries import MAX_PAGE, IconQueries
from app.modules.catalog.domain.icons import IconSet
from app.modules.catalog.domain.repositories import IconFilter

router = APIRouter(tags=["catalog"])

Queries = Annotated[IconQueries, Depends(get_icon_queries)]


@router.get(
    "/catalog/icons",
    response_model=IconPageOut,
    response_model_by_alias=True,
    summary="List catalog icons",
)
async def list_icons(
    queries: Queries,
    *,
    provider: str | None = None,
    icon_set: Annotated[IconSet | None, Query(alias="set")] = None,
    category: str | None = None,
    q: Annotated[str | None, Query(max_length=100, description="search name, service or key")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 100,
    cursor: str | None = None,
) -> IconPageOut:
    page = await queries.list_icons(
        IconFilter(provider_id=provider, icon_set=icon_set, category=category, search=q),
        cursor=cursor,
        limit=limit,
    )
    return IconPageOut.model_validate(page)


@router.get(
    "/catalog/icons/{key:path}",
    response_model=IconOut,
    response_model_by_alias=True,
    summary="Get one icon by key (e.g. aws/service/compute/amazon-ec2)",
)
async def get_icon(key: str, queries: Queries) -> IconOut:
    icon = await queries.get_icon(key)
    if icon is None:
        raise NotFoundError(f"Icon {key!r} not found", code="OCTO_CATALOG_ICON_NOT_FOUND")
    return IconOut.model_validate(icon)
