"""Unit of Work: one request = one transaction, committed only when the handler succeeds.

Read-only routes can keep using ``get_session``. Write routes depend on ``WriteSession`` so a
use case that raises (validation, 403, 404) leaves nothing behind. Services never call ``commit``;
the transaction boundary is an API-layer concern, which keeps every use case composable.

``WriteSession`` commits *before* the response is sent (``scope="function"``). FastAPI's default
for a ``yield`` dependency is to finish after the response, which let a client receive ``201`` and
send its next request (``POST /projects/{id}/architectures``) before the project was committed:
a ``404`` for something it had just created. Committing first also means a failed commit is a
``500``, never a success the database doesn't have.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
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


WriteSession = Annotated[AsyncSession, Depends(get_write_session, scope="function")]
