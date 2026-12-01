"""Protocols the dsl module needs from other modules (implemented in ``adapters/``).

The DSL is stateless: it reads kinds from ``catalog``, the head graph from ``warehouse``, version
snapshots from ``versions``, and asks the warehouse to dry-run ops. It never writes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol
from uuid import UUID

from app.modules.dsl.domain.graph import GraphModel
from app.modules.dsl.domain.kinds import DslKind


class DslCatalog(Protocol):
    async def kinds(self) -> list[DslKind]: ...


class DslGraphReader(Protocol):
    async def head(self, org_id: UUID, architecture_id: UUID) -> GraphModel | None: ...

    async def version(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> GraphModel | None: ...


class DslValidator(Protocol):
    async def validate(
        self, org_id: UUID, architecture_id: UUID, ops: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Warehouse dry run; returns camelCase issues (``code, message, blocking, path``)."""
        ...


__all__ = ["DslCatalog", "DslGraphReader", "DslValidator"]
