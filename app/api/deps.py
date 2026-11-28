"""Shared FastAPI dependencies (db session, current actor, tenant scope)."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db.session import get_session
from app.modules.catalog.application.queries import KindQueries
from app.modules.catalog.infrastructure.repositories import SqlKindRepository
from app.modules.catalog.ports.inbound import CatalogPort


def get_catalog_port(session: Annotated[AsyncSession, Depends(get_session)]) -> CatalogPort:
    """Wire the catalog for other modules (warehouse, dsl, ui_schema, agents, mcp).

    This lives in the composition root rather than in a module adapter on purpose: the import
    contract only allows ``adapters/`` → another module's ``ports.inbound``, so the concrete
    implementation has to be assembled where importing ``catalog.application`` is legal.
    Consumers (routes/workers) depend on ``CatalogPort`` and pass it into their services.
    """
    return KindQueries(SqlKindRepository(session), get_settings().assets_cdn_base_url)
