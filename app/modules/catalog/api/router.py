"""FastAPI APIRouter for the catalog module (mounted under the API version prefix)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.errors import NotFoundError
from app.modules.catalog.api.dependencies import get_icon_queries, get_kind_queries
from app.modules.catalog.api.schemas import (
    IconOut,
    IconPageOut,
    KindConnectionOut,
    KindOut,
    KindPageOut,
    KindParentOut,
    KindSummaryOut,
)
from app.modules.catalog.application.queries import MAX_KIND_PAGE, MAX_PAGE, IconQueries, KindQueries
from app.modules.catalog.domain.icons import IconSet
from app.modules.catalog.domain.repositories import IconFilter
from app.modules.catalog.domain.value_objects import ResourceShape
from app.modules.catalog.ports.inbound import KindDTO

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


@router.get(
    "/catalog/kinds",
    response_model=KindPageOut,
    response_model_by_alias=True,
    summary="List resource kinds (palette-sized summaries)",
)
async def list_kinds(
    queries: Annotated[KindQueries, Depends(get_kind_queries)],
    *,
    provider: Annotated[str, Query(max_length=16)] = "aws",
    category: Annotated[str | None, Query(max_length=64)] = None,
    canonical: Annotated[str | None, Query(max_length=64)] = None,
    shape: ResourceShape | None = None,
    q: Annotated[str | None, Query(max_length=100, description="search type key or name")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_KIND_PAGE)] = 100,
    cursor: str | None = None,
) -> KindPageOut:
    page = await queries.list_kinds(
        provider=provider,
        category=category,
        shape=shape.value if shape else None,
        canonical_kind=canonical,
        search=q,
        cursor=cursor,
        limit=limit,
    )
    return KindPageOut(
        data=[_summary(item) for item in page.data],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/catalog/kinds/{type_key}",
    response_model=KindOut,
    response_model_by_alias=True,
    summary="Get one resource kind with its config schema (e.g. aws_lambda_function)",
)
async def get_kind(type_key: str, queries: Annotated[KindQueries, Depends(get_kind_queries)]) -> KindOut:
    kind = await queries.get_kind(type_key)
    if kind is None:
        raise NotFoundError(f"Kind {type_key!r} not found", code="OCTO_CATALOG_KIND_NOT_FOUND")
    return _detail(kind)


def _summary(kind: KindDTO) -> KindSummaryOut:
    hints = kind.ui_hints
    return KindSummaryOut(
        type_key=kind.type_key,
        display_name=kind.display_name,
        provider=kind.provider,
        service=kind.service,
        category=kind.category,
        canonical_kind=kind.canonical_kind,
        scope_level=kind.scope_level,
        role=kind.role,
        is_container=kind.is_container,
        kind_version=kind.kind_version,
        source_version=kind.source_version,
        icon_key=kind.icon_key,
        icon_url=kind.icon_url,
        required_attrs=kind.required_attrs,
        network_scope=(hints.get("network") or {}).get("scope"),
        shape=hints.get("shape"),
        default_size=hints.get("defaultSize"),
        color=hints.get("color"),
    )


def _detail(kind: KindDTO) -> KindOut:
    return KindOut(
        **_summary(kind).model_dump(),
        defaults=kind.defaults,
        ui_hints=kind.ui_hints,
        network=kind.network,
        allowed_parents=kind.allowed_parents,
        parents=[
            KindParentOut(kind=parent.kind, via=parent.via, required=parent.required)
            for parent in kind.parents
        ],
        companions=kind.companions,
        connections=[
            KindConnectionOut(
                direction=connection.direction,
                kind=connection.kind,
                intents=connection.intents,
                actions=connection.actions,
                compiles=connection.compiles,
            )
            for connection in kind.connections
        ],
        json_schema=kind.json_schema,
    )
