"""Diagnostics with line/column and stable codes.

Import-free on purpose (the domain layer must not depend on ``app.core``). Codes are an API
contract: add, never rename. Positions are 1-based; ``end_col`` is exclusive.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

DiagnosticSeverity = Literal["error", "warning", "info"]

# --- lexer -------------------------------------------------------------------------------------
LEX_TAB = "OCTO_DSL_LEX_TAB"
LEX_UNTERMINATED_STRING = "OCTO_DSL_LEX_UNTERMINATED_STRING"
LEX_BAD_JSON = "OCTO_DSL_LEX_BAD_JSON"
LEX_UNEXPECTED_CHAR = "OCTO_DSL_LEX_UNEXPECTED_CHAR"

# --- parser ------------------------------------------------------------------------------------
PARSE_INDENT = "OCTO_DSL_PARSE_INDENT"
PARSE_EXPECTED_HANDLE = "OCTO_DSL_PARSE_EXPECTED_HANDLE"
PARSE_BAD_HANDLE = "OCTO_DSL_PARSE_BAD_HANDLE"
PARSE_BAD_KEY = "OCTO_DSL_PARSE_BAD_KEY"
PARSE_EXPECTED_VALUE = "OCTO_DSL_PARSE_EXPECTED_VALUE"
PARSE_DUPLICATE_KEY = "OCTO_DSL_PARSE_DUPLICATE_KEY"
PARSE_BAD_EDGE = "OCTO_DSL_PARSE_BAD_EDGE"
PARSE_EDGE_INDENT = "OCTO_DSL_PARSE_EDGE_INDENT"
PARSE_HEADER = "OCTO_DSL_PARSE_HEADER"
PARSE_UNEXPECTED_TOKEN = "OCTO_DSL_PARSE_UNEXPECTED_TOKEN"  # noqa: S105 - a code, not a secret

# --- semantics (catalog) -----------------------------------------------------------------------
SEM_UNKNOWN_KIND = "OCTO_DSL_SEM_UNKNOWN_KIND"
SEM_UNKNOWN_KEY = "OCTO_DSL_SEM_UNKNOWN_KEY"
SEM_TYPE = "OCTO_DSL_SEM_TYPE"
SEM_INVALID_PARENT = "OCTO_DSL_SEM_INVALID_PARENT"
SEM_DUPLICATE_HANDLE = "OCTO_DSL_SEM_DUPLICATE_HANDLE"
SEM_UNKNOWN_HANDLE = "OCTO_DSL_SEM_UNKNOWN_HANDLE"
SEM_INVALID_EDGE = "OCTO_DSL_SEM_INVALID_EDGE"
SEM_INVALID_INTENT = "OCTO_DSL_SEM_INVALID_INTENT"
SEM_INVALID_ACTION = "OCTO_DSL_SEM_INVALID_ACTION"
SEM_DUPLICATE_EDGE = "OCTO_DSL_SEM_DUPLICATE_EDGE"
SEM_HEADER_MISMATCH = "OCTO_DSL_SEM_HEADER_MISMATCH"
SEM_UNKNOWN_OWNER = "OCTO_DSL_SEM_UNKNOWN_OWNER"
SEM_INVALID_OWNER = "OCTO_DSL_SEM_INVALID_OWNER"

# --- compiler (text vs current graph) ----------------------------------------------------------
COMPILE_UNKNOWN_RENAME = "OCTO_DSL_COMPILE_UNKNOWN_RENAME"
COMPILE_RENAME_CONFLICT = "OCTO_DSL_COMPILE_RENAME_CONFLICT"
COMPILE_KIND_CHANGE = "OCTO_DSL_COMPILE_KIND_CHANGE"
COMPILE_OWNER_CHANGE = "OCTO_DSL_COMPILE_OWNER_CHANGE"
COMPILE_TOO_MANY_OPS = "OCTO_DSL_COMPILE_TOO_MANY_OPS"
#: A warehouse validation issue mapped back onto the text (the original code is in ``data``).
COMPILE_WAREHOUSE = "OCTO_DSL_COMPILE_WAREHOUSE"

# --- limits ------------------------------------------------------------------------------------
TOO_LARGE = "OCTO_DSL_413_TOO_LARGE"


@dataclass(frozen=True, slots=True)
class Span:
    line: int
    col: int
    end_line: int
    end_col: int

    @staticmethod
    def point(line: int, col: int, width: int = 1) -> Span:
        return Span(line, col, line, col + max(width, 1))

    def to(self, other: Span) -> Span:
        return Span(self.line, self.col, other.end_line, other.end_col)


#: Used when a diagnostic has no better location (e.g. a graph-level warehouse issue).
DOCUMENT_SPAN = Span(1, 1, 1, 1)


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    message: str
    span: Span
    severity: DiagnosticSeverity = "error"
    #: Optional machine-readable hint, e.g. ``{"replace": "aws_subnet"}``.
    fix: dict[str, Any] | None = None
    #: Extra context (e.g. the warehouse code a ``COMPILE_WAREHOUSE`` issue came from).
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def is_error(self) -> bool:
        return self.severity == "error"


def has_errors(diagnostics: list[Diagnostic] | tuple[Diagnostic, ...]) -> bool:
    return any(d.is_error for d in diagnostics)


def sort_diagnostics(diagnostics: list[Diagnostic]) -> list[Diagnostic]:
    """Stable order for API output: by position, then code."""
    return sorted(diagnostics, key=lambda d: (d.span.line, d.span.col, d.code, d.message))
