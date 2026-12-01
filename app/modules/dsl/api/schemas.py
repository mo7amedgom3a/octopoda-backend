"""Request/response schemas for the dsl API (camelCase, public ids)."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.dsl.application.policy import MAX_TEXT_BYTES
from app.modules.dsl.ports.inbound import (
    CompileResultDTO,
    DiagnosticDTO,
    FormatResultDTO,
    ParseResultDTO,
)

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_RENAMES_MAX = 500


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ApiInput(ApiModel):
    model_config = ConfigDict(extra="forbid")


# --- inputs ------------------------------------------------------------------------------------


class ParseIn(ApiInput):
    # The byte limit is enforced by the service (413); this only bounds what pydantic reads.
    text: str = Field(max_length=MAX_TEXT_BYTES * 4)
    architecture_name: str | None = Field(default=None, max_length=128)


class FormatIn(ApiInput):
    text: str = Field(max_length=MAX_TEXT_BYTES * 4)


class CompileIn(ApiInput):
    text: str = Field(max_length=MAX_TEXT_BYTES * 4)
    renames: dict[str, str] = Field(
        default_factory=dict,
        max_length=_RENAMES_MAX,
        description="Old handle → new handle (editor rename-symbol); `was` clauses also work",
    )


# --- outputs -----------------------------------------------------------------------------------


class DiagnosticOut(ApiModel):
    code: str
    message: str
    severity: str
    line: int
    column: int
    end_line: int
    end_column: int
    fix: dict[str, Any] | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def of(cls, dto: DiagnosticDTO) -> DiagnosticOut:
        return cls(
            code=dto.code,
            message=dto.message,
            severity=dto.severity,
            line=dto.line,
            column=dto.column,
            end_line=dto.end_line,
            end_column=dto.end_column,
            fix=dto.fix,
            data=dto.data,
        )


class OutlineComponentOut(ApiModel):
    handle: str
    kind: str
    type_key: str | None
    parent: str | None
    owner: str | None
    line: int


class OutlineEdgeOut(ApiModel):
    source: str
    target: str
    intent: str
    line: int


class ParseOut(ApiModel):
    ok: bool
    architecture: str | None
    components: list[OutlineComponentOut]
    edges: list[OutlineEdgeOut]
    diagnostics: list[DiagnosticOut]

    @classmethod
    def of(cls, dto: ParseResultDTO) -> ParseOut:
        return cls(
            ok=dto.ok,
            architecture=dto.architecture,
            components=[
                OutlineComponentOut(
                    handle=c.handle,
                    kind=c.kind,
                    type_key=c.type_key,
                    parent=c.parent,
                    owner=c.owner,
                    line=c.line,
                )
                for c in dto.components
            ],
            edges=[
                OutlineEdgeOut(source=e.source, target=e.target, intent=e.intent, line=e.line)
                for e in dto.edges
            ],
            diagnostics=[DiagnosticOut.of(d) for d in dto.diagnostics],
        )


class FormatOut(ApiModel):
    ok: bool
    text: str
    diagnostics: list[DiagnosticOut]

    @classmethod
    def of(cls, dto: FormatResultDTO) -> FormatOut:
        return cls(ok=dto.ok, text=dto.text, diagnostics=[DiagnosticOut.of(d) for d in dto.diagnostics])


class CompileSummaryOut(ApiModel):
    added: list[str]
    updated: list[str]
    renamed: dict[str, str]
    reparented: list[str]
    removed: list[str]
    edges_added: int
    edges_updated: int
    edges_removed: int


class CompileOut(ApiModel):
    """``ops`` are ready for ``POST /architectures/{a}/change-sets`` with
    ``baseRevision`` and ``source.component = "dsl"``; nothing was applied."""

    ok: bool
    base_revision: int
    ops: list[dict[str, Any]]
    summary: CompileSummaryOut
    diagnostics: list[DiagnosticOut]

    @classmethod
    def of(cls, dto: CompileResultDTO) -> CompileOut:
        s = dto.summary
        return cls(
            ok=dto.ok,
            base_revision=dto.base_revision,
            ops=[public_op(op) for op in dto.ops],
            summary=CompileSummaryOut(
                added=list(s.added),
                updated=list(s.updated),
                renamed=dict(s.renamed),
                reparented=list(s.reparented),
                removed=list(s.removed),
                edges_added=s.edges_added,
                edges_updated=s.edges_updated,
                edges_removed=s.edges_removed,
            ),
            diagnostics=[DiagnosticOut.of(d) for d in dto.diagnostics],
        )


class DslTextOut(ApiModel):
    architecture: str
    revision: int
    text: str


# --- public ids in ops -------------------------------------------------------------------------


def _public(value: Any, prefix: IdPrefix) -> Any:
    if isinstance(value, str) and _UUID.fullmatch(value):
        return encode(prefix, UUID(value))
    return value


def public_op(op: dict[str, Any]) -> dict[str, Any]:
    """Rewrite UUID strings in a domain op to ``cmp_…``/``edg_…`` (temp ids stay as they are)."""
    out = dict(op)
    kind = str(op.get("op"))
    target_prefix = IdPrefix.EDGE if kind.startswith("edge.") else IdPrefix.COMPONENT
    if "targetId" in out:
        out["targetId"] = _public(out["targetId"], target_prefix)
    if "parentId" in out:
        out["parentId"] = _public(out["parentId"], IdPrefix.COMPONENT)
    if isinstance(out.get("component"), dict):
        draft = dict(out["component"])
        for key in ("parentId", "ownedById"):
            if key in draft:
                draft[key] = _public(draft[key], IdPrefix.COMPONENT)
        out["component"] = draft
    if isinstance(out.get("edge"), dict):
        edge = dict(out["edge"])
        for key in ("fromId", "toId"):
            if key in edge:
                edge[key] = _public(edge[key], IdPrefix.COMPONENT)
        out["edge"] = edge
    return out
