""".octo tokenizer (indentation-aware, line-oriented).

The language is one statement per line, so the lexer returns :class:`LexedLine` records (indent
width + tokens) instead of INDENT/DEDENT tokens; the parser turns indent widths into containment.

Token rules:

* ``#`` at a token boundary starts a comment to the end of the line.
* ``->`` is always an arrow (handles cannot contain ``>``), so ``a->b`` lexes as three tokens.
* ``:`` is a token when it stands alone or ends a word (``orders-dlq: publishes_to``); inside a
  word it is literal (``postgres:5432``, ``s3:PutObject``).
* After ``=``, a ``[`` or ``{`` starts a JSON literal scanned to its balanced close.
* ``"..."`` is a JSON string (escapes allowed).
* Tabs in indentation are an error; the lexer never raises.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum

from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.diagnostics import Diagnostic, Span


class TokenType(StrEnum):
    WORD = "word"
    STRING = "string"
    JSON = "json"
    EQUALS = "="
    ARROW = "->"
    COLON = ":"
    LBRACKET = "["
    RBRACKET = "]"
    COMMA = ","


@dataclass(frozen=True, slots=True)
class Token:
    type: TokenType
    text: str  # raw source text
    span: Span
    value: object = None  # decoded value for STRING / JSON


@dataclass(slots=True)
class LexedLine:
    number: int
    indent: int
    tokens: list[Token] = field(default_factory=list)

    @property
    def span(self) -> Span:
        if not self.tokens:
            return Span.point(self.number, self.indent + 1)
        return self.tokens[0].span.to(self.tokens[-1].span)


_WORD_STOP = set(' \t=[],"{}#')


def tokenize(text: str) -> tuple[list[LexedLine], list[Diagnostic]]:
    lines: list[LexedLine] = []
    diagnostics: list[Diagnostic] = []
    # Only '\n' ends a line (str.splitlines would also split on U+2028, \x85, \x0c… inside a
    # quoted value). A trailing '\r' (CRLF files) is dropped with the other trailing whitespace.
    for number, raw in enumerate(text.split("\n"), start=1):
        line = _lex_line(number, raw.rstrip(" \t\r"), diagnostics)
        if line is not None:
            lines.append(line)
    return lines, diagnostics


def _lex_line(number: int, raw: str, diagnostics: list[Diagnostic]) -> LexedLine | None:
    indent = 0
    while indent < len(raw) and raw[indent] in " \t":
        indent += 1
    if indent == len(raw) or raw[indent] == "#":
        return None  # blank or comment-only
    if "\t" in raw[:indent]:
        diagnostics.append(
            Diagnostic(
                codes.LEX_TAB,
                "Indent with spaces, not tabs.",
                Span(number, 1, number, indent + 1),
            )
        )
        indent = len(raw[:indent].expandtabs(4))
        raw = " " * indent + raw[len(raw) - len(raw.lstrip(" \t")) :]
    line = LexedLine(number=number, indent=indent)
    _Scanner(number, raw, indent, line.tokens, diagnostics).run()
    return line if line.tokens else None


class _Scanner:
    def __init__(
        self,
        number: int,
        raw: str,
        start: int,
        out: list[Token],
        diagnostics: list[Diagnostic],
    ) -> None:
        self.n = number
        self.s = raw
        self.i = start
        self.out = out
        self.diagnostics = diagnostics

    def span(self, start: int, end: int) -> Span:
        return Span(self.n, start + 1, self.n, end + 1)

    def emit(self, kind: TokenType, start: int, end: int, value: object = None) -> None:
        self.out.append(Token(kind, self.s[start:end], self.span(start, end), value))

    def run(self) -> None:
        s = self.s
        while self.i < len(s):
            ch = s[self.i]
            if ch in " \t":
                self.i += 1
            elif ch == "#":
                return  # comment to end of line
            elif ch == '"':
                self.string()
            elif ch in "[{" and self.out and self.out[-1].type is TokenType.EQUALS:
                self.json_literal()
            elif ch == "=":
                self.emit(TokenType.EQUALS, self.i, self.i + 1)
                self.i += 1
            elif ch == "[":
                self.emit(TokenType.LBRACKET, self.i, self.i + 1)
                self.i += 1
            elif ch == "]":
                self.emit(TokenType.RBRACKET, self.i, self.i + 1)
                self.i += 1
            elif ch == ",":
                self.emit(TokenType.COMMA, self.i, self.i + 1)
                self.i += 1
            elif ch in "{}":
                self.diagnostics.append(
                    Diagnostic(
                        codes.LEX_UNEXPECTED_CHAR,
                        f"Unexpected '{ch}': object literals are only allowed after '='.",
                        self.span(self.i, self.i + 1),
                    )
                )
                self.i += 1
            elif s.startswith("->", self.i):
                self.emit(TokenType.ARROW, self.i, self.i + 2)
                self.i += 2
            else:
                self.word()

    def word(self) -> None:
        s, start = self.s, self.i
        while self.i < len(s) and s[self.i] not in _WORD_STOP and not s.startswith("->", self.i):
            self.i += 1
        end = self.i
        if s[start:end] == ":":
            self.emit(TokenType.COLON, start, end)
            return
        if end - start > 1 and s[end - 1] == ":":
            self.emit(TokenType.WORD, start, end - 1)
            self.emit(TokenType.COLON, end - 1, end)
            return
        self.emit(TokenType.WORD, start, end)

    def string(self) -> None:
        s, start = self.s, self.i
        j = start + 1
        while j < len(s):
            if s[j] == "\\":
                j += 2
                continue
            if s[j] == '"':
                break
            j += 1
        if j >= len(s):
            self.diagnostics.append(
                Diagnostic(
                    codes.LEX_UNTERMINATED_STRING,
                    "Unterminated string: add a closing '\"'.",
                    self.span(start, len(s)),
                )
            )
            self.emit(TokenType.STRING, start, len(s), s[start + 1 :])
            self.i = len(s)
            return
        raw = s[start : j + 1]
        try:
            value: object = json.loads(raw)
        except ValueError:
            self.diagnostics.append(
                Diagnostic(
                    codes.LEX_UNTERMINATED_STRING,
                    "Invalid escape in string.",
                    self.span(start, j + 1),
                )
            )
            value = raw[1:-1]
        self.emit(TokenType.STRING, start, j + 1, value)
        self.i = j + 1

    def json_literal(self) -> None:
        s, start = self.s, self.i
        depth, j, in_string = 0, start, False
        while j < len(s):
            ch = s[j]
            if in_string:
                if ch == "\\":
                    j += 1
                elif ch == '"':
                    in_string = False
            elif ch == '"':
                in_string = True
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        end = min(j + 1, len(s))
        raw = s[start:end]
        try:
            value = json.loads(raw)
        except ValueError:
            self.diagnostics.append(
                Diagnostic(
                    codes.LEX_BAD_JSON,
                    'Invalid JSON value: lists and objects use JSON syntax, e.g. ["a", "b"] or {"k": 1}.',
                    self.span(start, end),
                )
            )
            value = None
        self.emit(TokenType.JSON, start, end, value)
        self.i = end
