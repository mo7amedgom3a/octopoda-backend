"""Repository port for layout documents (one row per architecture/view/user)."""

from typing import Protocol
from uuid import UUID

from app.modules.layout.domain.entities import LayoutDocument


class LayoutRepository(Protocol):
    async def get(
        self, org_id: UUID, architecture_id: UUID, view_id: str, user_id: UUID | None
    ) -> LayoutDocument | None: ...

    async def upsert(self, document: LayoutDocument) -> LayoutDocument: ...
