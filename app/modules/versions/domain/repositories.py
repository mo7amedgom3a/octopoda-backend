"""Repository ports for versions and their frozen evidence links."""

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from app.modules.versions.domain.entities import Version, VersionEvidence
from app.shared.pagination import CursorKey


class VersionRepository(Protocol):
    async def get(self, version_id: UUID) -> Version | None: ...

    async def get_by_seq(self, org_id: UUID, architecture_id: UUID, seq: int) -> Version | None: ...

    async def latest(self, org_id: UUID, architecture_id: UUID) -> Version | None: ...

    async def find(
        self, org_id: UUID, architecture_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[Version]: ...

    async def insert(self, version: Version) -> Version: ...


class VersionEvidenceRepository(Protocol):
    async def link(self, links: Sequence[VersionEvidence]) -> None: ...

    async def list_for_version(self, version_id: UUID) -> list[VersionEvidence]: ...
