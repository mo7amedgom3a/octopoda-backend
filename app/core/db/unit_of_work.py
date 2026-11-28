"""Unit of Work: one request = one transaction, committed only when the handler succeeds.

Read-only routes can keep using ``get_session``. Write routes depend on ``get_write_session`` so a
use case that raises (validation, 403, 404) leaves nothing behind. Services never call ``commit``;
the transaction boundary is an API-layer concern, which keeps every use case composable.
"""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope


async def get_write_session() -> AsyncIterator[AsyncSession]:
    async with session_scope() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        else:
            await session.commit()
