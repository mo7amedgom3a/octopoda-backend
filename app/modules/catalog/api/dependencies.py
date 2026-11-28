"""FastAPI dependencies that wire application services for this module."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db.session import get_session
from app.modules.catalog.application.queries import IconQueries, KindQueries
from app.modules.catalog.infrastructure.repositories import SqlIconRepository, SqlKindRepository


def get_icon_queries(session: Annotated[AsyncSession, Depends(get_session)]) -> IconQueries:
    return IconQueries(SqlIconRepository(session), get_settings().assets_cdn_base_url)


def get_kind_queries(session: Annotated[AsyncSession, Depends(get_session)]) -> KindQueries:
    return KindQueries(SqlKindRepository(session), get_settings().assets_cdn_base_url)
