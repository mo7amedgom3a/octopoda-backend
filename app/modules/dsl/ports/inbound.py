"""Public contract of the dsl module: ``DslPort`` + DTOs other modules (agents, mcp) may import.

The port is read/compile only. ``compile`` returns warehouse ops (camelCase dicts with UUID
strings) that the caller submits as a change set (``origin: dsl``) or hands to
``WarehousePort.propose``; it never applies anything. Callers resolve tenancy first.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class DiagnosticDTO:
    code: str
    message: str
    severity: str  # error | warning | info
    line: int
    column: int
    end_line: int
    end_column: int
    fix: dict[str, Any] | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OutlineComponentDTO:
    handle: str
    kind: str  # as written
    type_key: str | None  # resolved catalog kind, None when unknown
    parent: str | None
    owner: str | None
    line: int


@dataclass(frozen=True, slots=True)
class OutlineEdgeDTO:
    source: str
    target: str
    intent: str
    line: int


@dataclass(frozen=True, slots=True)
class ParseResultDTO:
    ok: bool
    diagnostics: tuple[DiagnosticDTO, ...]
    architecture: str | None = None
    components: tuple[OutlineComponentDTO, ...] = ()
    edges: tuple[OutlineEdgeDTO, ...] = ()


@dataclass(frozen=True, slots=True)
class FormatResultDTO:
    ok: bool
    text: str
    diagnostics: tuple[DiagnosticDTO, ...]


@dataclass(frozen=True, slots=True)
class CompileSummaryDTO:
    added: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    renamed: dict[str, str] = field(default_factory=dict)
    reparented: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    edges_added: int = 0
    edges_updated: int = 0
    edges_removed: int = 0


@dataclass(frozen=True, slots=True)
class CompileResultDTO:
    """``ok`` = no error diagnostics. ``ops`` are empty when not ok.

    ``base_revision`` is the graph revision the ops were computed against: submit the change set
    with it; a newer head returns the warehouse's 409 and the client recompiles.
    """

    ok: bool
    base_revision: int
    ops: tuple[dict[str, Any], ...]
    diagnostics: tuple[DiagnosticDTO, ...]
    summary: CompileSummaryDTO


@dataclass(frozen=True, slots=True)
class PrintResultDTO:
    text: str
    revision: int | None = None  # head graph revision (None for a version print)


class DslPort(Protocol):
    async def parse(self, text: str, *, architecture_name: str | None = None) -> ParseResultDTO: ...

    async def format(self, text: str) -> FormatResultDTO: ...

    async def compile(
        self,
        org_id: UUID,
        architecture_id: UUID,
        text: str,
        *,
        renames: dict[str, str] | None = None,
        architecture_name: str | None = None,
    ) -> CompileResultDTO: ...

    async def print_head(
        self, org_id: UUID, architecture_id: UUID, *, architecture_name: str | None = None
    ) -> PrintResultDTO: ...

    async def print_version(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        architecture_name: str | None = None,
    ) -> PrintResultDTO | None: ...


__all__ = [
    "CompileResultDTO",
    "CompileSummaryDTO",
    "DiagnosticDTO",
    "DslPort",
    "FormatResultDTO",
    "OutlineComponentDTO",
    "OutlineEdgeDTO",
    "ParseResultDTO",
    "PrintResultDTO",
]
