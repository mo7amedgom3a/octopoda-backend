"""DSL use cases: parse, format, compile, print head/version, language spec.

Stateless orchestration over the pure domain (lexer → parser → semantics → compiler/printer).
``compile`` also dry-runs the ops through the warehouse and maps its issues back onto the text,
so the editor shows warehouse rules on the right line. Nothing here writes.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from app.modules.dsl.application.errors import DslTooLargeError
from app.modules.dsl.application.language import language_spec
from app.modules.dsl.application.policy import MAX_DECLARATIONS, MAX_DEPTH, MAX_TEXT_BYTES
from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.ast import Document, NodeDecl
from app.modules.dsl.domain.compiler import CompileResult, compile_document, document_graph
from app.modules.dsl.domain.diagnostics import (
    DOCUMENT_SPAN,
    Diagnostic,
    Span,
    has_errors,
    sort_diagnostics,
)
from app.modules.dsl.domain.graph import GraphModel
from app.modules.dsl.domain.kinds import KindIndex
from app.modules.dsl.domain.parser import parse
from app.modules.dsl.domain.printer import print_graph
from app.modules.dsl.domain.semantics import check
from app.modules.dsl.ports.inbound import (
    CompileResultDTO,
    CompileSummaryDTO,
    DiagnosticDTO,
    FormatResultDTO,
    OutlineComponentDTO,
    OutlineEdgeDTO,
    ParseResultDTO,
    PrintResultDTO,
)
from app.modules.dsl.ports.outbound import DslCatalog, DslGraphReader, DslValidator

_OP_PATH = re.compile(r"^/ops/(\d+)(/.*)?$")


class DslService:
    """Implements :class:`app.modules.dsl.ports.inbound.DslPort` structurally."""

    def __init__(
        self,
        catalog: DslCatalog,
        graphs: DslGraphReader,
        validator: DslValidator,
    ) -> None:
        self._catalog = catalog
        self._graphs = graphs
        self._validator = validator
        self._index: KindIndex | None = None

    async def index(self) -> KindIndex:
        if self._index is None:
            self._index = KindIndex(await self._catalog.kinds())
        return self._index

    # -- parse / format -------------------------------------------------------------------------

    async def parse(self, text: str, *, architecture_name: str | None = None) -> ParseResultDTO:
        document, diagnostics = _parse_limited(text)
        resolved, semantic = check(document, await self.index(), architecture_name=architecture_name)
        diagnostics += semantic
        return ParseResultDTO(
            ok=not has_errors(diagnostics),
            diagnostics=_dtos(diagnostics),
            architecture=document.header.name if document.header else None,
            components=tuple(
                OutlineComponentDTO(
                    handle=node.handle,
                    kind=node.kind,
                    type_key=resolved.kinds.get(node.handle),
                    parent=node.parent,
                    owner=node.owner,
                    line=node.span.line,
                )
                for node in document.walk()
            ),
            edges=tuple(
                OutlineEdgeDTO(
                    source=edge.source,
                    target=edge.target,
                    intent=resolved.intents.get(position, edge.intent),
                    line=edge.span.line,
                )
                for position, edge in enumerate(document.edges)
            ),
        )

    async def format(self, text: str) -> FormatResultDTO:
        document, diagnostics = _parse_limited(text)
        resolved, semantic = check(document, await self.index())
        diagnostics += semantic
        if has_errors(diagnostics):
            return FormatResultDTO(ok=False, text=text, diagnostics=_dtos(diagnostics))
        name = document.header.name if document.header else None
        formatted = print_graph(document_graph(document, resolved), architecture_name=name)
        return FormatResultDTO(ok=True, text=formatted, diagnostics=_dtos(diagnostics))

    # -- compile --------------------------------------------------------------------------------

    async def compile(
        self,
        org_id: UUID,
        architecture_id: UUID,
        text: str,
        *,
        renames: dict[str, str] | None = None,
        architecture_name: str | None = None,
    ) -> CompileResultDTO:
        document, diagnostics = _parse_limited(text)
        resolved, semantic = check(document, await self.index(), architecture_name=architecture_name)
        diagnostics += semantic
        graph = await self._graphs.head(org_id, architecture_id) or GraphModel.empty()
        if has_errors(diagnostics):
            return _compile_dto(graph.revision, None, diagnostics)
        result = compile_document(document, resolved, graph, renames=renames)
        diagnostics += result.diagnostics
        if not has_errors(diagnostics) and result.ops:
            issues = await self._validator.validate(org_id, architecture_id, result.ops)
            diagnostics += [_from_warehouse(issue, result.op_spans) for issue in issues]
        return _compile_dto(graph.revision, result, diagnostics)

    # -- print ----------------------------------------------------------------------------------

    async def print_head(
        self, org_id: UUID, architecture_id: UUID, *, architecture_name: str | None = None
    ) -> PrintResultDTO:
        graph = await self._graphs.head(org_id, architecture_id) or GraphModel.empty()
        return PrintResultDTO(
            text=print_graph(graph, architecture_name=architecture_name),
            revision=graph.revision,
        )

    async def print_version(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        architecture_name: str | None = None,
    ) -> PrintResultDTO | None:
        graph = await self._graphs.version(org_id, architecture_id, version_id)
        if graph is None:
            return None
        return PrintResultDTO(text=print_graph(graph, architecture_name=architecture_name))

    async def language(self) -> dict[str, Any]:
        return language_spec(await self.index())


# --- helpers -------------------------------------------------------------------------------------


def _parse_limited(text: str) -> tuple[Document, list[Diagnostic]]:
    size = len(text.encode("utf-8"))
    if size > MAX_TEXT_BYTES:
        raise DslTooLargeError(
            f"The text is {size} bytes; the limit is {MAX_TEXT_BYTES}.",
            details={"limit": MAX_TEXT_BYTES, "size": size},
        )
    document, diagnostics = parse(text)
    nodes = document.walk()
    if len(nodes) + len(document.edges) > MAX_DECLARATIONS:
        raise DslTooLargeError(
            f"The text declares more than {MAX_DECLARATIONS} components and edges.",
            details={"limit": MAX_DECLARATIONS},
        )
    if _depth(document.roots) > MAX_DEPTH:
        raise DslTooLargeError(f"Nesting is deeper than {MAX_DEPTH} levels.", details={"limit": MAX_DEPTH})
    return document, diagnostics


def _depth(nodes: list[NodeDecl]) -> int:
    deepest, stack = 0, [(node, 1) for node in nodes]
    while stack:
        node, depth = stack.pop()
        deepest = max(deepest, depth)
        stack.extend((child, depth + 1) for child in node.children)
    return deepest


def _from_warehouse(issue: dict[str, Any], spans: list[Span]) -> Diagnostic:
    path = str(issue.get("path") or "")
    match = _OP_PATH.match(path)
    span = DOCUMENT_SPAN
    if match is not None and int(match.group(1)) < len(spans):
        span = spans[int(match.group(1))]
    blocking = issue.get("blocking", True)
    return Diagnostic(
        codes.COMPILE_WAREHOUSE,
        str(issue.get("message") or "The warehouse rejected this change."),
        span,
        severity="error" if blocking else "warning",
        fix=issue.get("fix") if isinstance(issue.get("fix"), dict) else None,
        data={"warehouseCode": issue.get("code"), "path": path or None},
    )


def _dtos(diagnostics: list[Diagnostic]) -> tuple[DiagnosticDTO, ...]:
    return tuple(
        DiagnosticDTO(
            code=d.code,
            message=d.message,
            severity=d.severity,
            line=d.span.line,
            column=d.span.col,
            end_line=d.span.end_line,
            end_column=d.span.end_col,
            fix=d.fix,
            data=dict(d.data),
        )
        for d in sort_diagnostics(diagnostics)
    )


def _compile_dto(
    revision: int, result: CompileResult | None, diagnostics: list[Diagnostic]
) -> CompileResultDTO:
    ok = not has_errors(diagnostics)
    summary = result.summary if result is not None else None
    return CompileResultDTO(
        ok=ok,
        base_revision=revision,
        ops=tuple(result.ops) if ok and result is not None else (),
        diagnostics=_dtos(diagnostics),
        summary=CompileSummaryDTO(
            added=tuple(summary.added),
            updated=tuple(summary.updated),
            renamed=dict(summary.renamed),
            reparented=tuple(summary.reparented),
            removed=tuple(summary.removed),
            edges_added=summary.edges_added,
            edges_updated=summary.edges_updated,
            edges_removed=summary.edges_removed,
        )
        if summary is not None
        else CompileSummaryDTO(),
    )


__all__ = ["DslService"]
