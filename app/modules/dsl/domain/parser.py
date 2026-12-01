""".octo parser: lexed lines → :class:`Document` AST + diagnostics.

Grammar (one statement per line)::

    header    := "architecture" NAME
    node      := KIND HANDLE ["of" HANDLE] ["was" HANDLE] attr*   # clauses in any order
    edge      := HANDLE "->" HANDLE ":" INTENT ["[" action ("," action)* "]"] [PROTO_PORT] attr*
    attr      := KEY ["=" value]            # a bare KEY means true
    value     := WORD | STRING | JSON
    KEY       := segment ("." segment)*     # segment = [A-Za-z0-9_-]+
    PROTO_PORT:= proto ":" port | proto | ":" port

Indentation is containment: a line indented deeper than the previous node is its child; a
shallower line must return to an indent already on the stack. Edges and the header live at
column 1. The parser never raises: a bad line produces a diagnostic and is skipped (its children
are re-attached to the nearest valid ancestor so later errors are still reported).
"""

from __future__ import annotations

import re

from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.ast import Attr, Document, EdgeDecl, Header, NodeDecl, Value
from app.modules.dsl.domain.diagnostics import Diagnostic, Span
from app.modules.dsl.domain.kinds import KEYWORD_ARCHITECTURE, KEYWORD_OF, KEYWORD_WAS
from app.modules.dsl.domain.lexer import LexedLine, Token, TokenType, tokenize

HANDLE_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
MAX_HANDLE = 128
KEY_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_INT_RE = re.compile(r"^-?(0|[1-9][0-9]*)$")
_FLOAT_RE = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][-+]?[0-9]+)?$")
_PORT_RE = re.compile(r"^[0-9]{1,5}$")


def parse(text: str) -> tuple[Document, list[Diagnostic]]:
    lines, diagnostics = tokenize(text)
    parser = _Parser(diagnostics)
    for line in lines:
        parser.line(line)
    return parser.document, diagnostics


def is_valid_handle(handle: str) -> bool:
    return len(handle) <= MAX_HANDLE and bool(HANDLE_RE.fullmatch(handle))


def type_word(text: str) -> Value:
    """Type an unquoted word: ``true``/``false``/``null``, integers, floats, else a string."""
    if text == "true":
        return True
    if text == "false":
        return False
    if text == "null":
        return None
    if _INT_RE.fullmatch(text):
        return int(text)
    if _FLOAT_RE.fullmatch(text):
        return float(text)
    return text


class _Parser:
    def __init__(self, diagnostics: list[Diagnostic]) -> None:
        self.document = Document()
        self.diagnostics = diagnostics
        # (indent, node | None). None marks a skipped (invalid) line whose children still nest.
        self.stack: list[tuple[int, NodeDecl | None]] = []
        self.seen_statement = False

    # -- helpers ---------------------------------------------------------------------------------

    def error(self, code: str, message: str, span: Span, **kw: object) -> None:
        fix = kw.get("fix")
        self.diagnostics.append(Diagnostic(code, message, span, fix=fix if isinstance(fix, dict) else None))

    # -- dispatch --------------------------------------------------------------------------------

    def line(self, line: LexedLine) -> None:
        tokens = line.tokens
        first = tokens[0]
        if first.type is TokenType.WORD and first.text == KEYWORD_ARCHITECTURE:
            self.header(line)
        elif any(t.type is TokenType.ARROW for t in tokens):
            self.edge(line)
        else:
            self.node(line)
        self.seen_statement = True

    def header(self, line: LexedLine) -> None:
        tokens = line.tokens
        if line.indent != 0 or self.seen_statement or self.document.header is not None:
            self.error(
                codes.PARSE_HEADER,
                "'architecture' must be the first statement, at column 1.",
                line.span,
            )
            return
        if len(tokens) < 2 or tokens[1].type is not TokenType.WORD:  # noqa: PLR2004
            self.error(codes.PARSE_HEADER, "Expected 'architecture <name>'.", line.span)
            return
        if len(tokens) > 2:  # noqa: PLR2004
            self.error(
                codes.PARSE_UNEXPECTED_TOKEN,
                "Unexpected tokens after the architecture name.",
                tokens[2].span.to(tokens[-1].span),
            )
        self.document.header = Header(tokens[1].text, line.span, tokens[1].span)

    # -- nodes -----------------------------------------------------------------------------------

    def _parent_for(self, line: LexedLine) -> tuple[bool, NodeDecl | None]:
        """Pop the indent stack for ``line``; return (ok, parent node)."""
        indent = line.indent
        dedented = False
        while self.stack and self.stack[-1][0] > indent:
            self.stack.pop()
            dedented = True
        if self.stack and self.stack[-1][0] == indent:
            self.stack.pop()
            parent = self._nearest_node()
            return True, parent
        if not self.stack and indent == 0:
            return True, None
        if self.stack and self.stack[-1][0] < indent and not dedented:
            return True, self._nearest_node()
        # Dedent to an indent that was never opened.
        self.error(
            codes.PARSE_INDENT,
            "Indentation does not match any enclosing block.",
            Span(line.number, 1, line.number, indent + 1),
        )
        return False, self._nearest_node()

    def _nearest_node(self) -> NodeDecl | None:
        for _, node in reversed(self.stack):
            if node is not None:
                return node
        return None

    def node(self, line: LexedLine) -> None:
        ok, parent = self._parent_for(line)
        decl = self._node_decl(line) if ok else None
        if decl is not None:
            decl.parent = parent.handle if parent else None
            (parent.children if parent else self.document.roots).append(decl)
        self.stack.append((line.indent, decl))

    def _node_decl(self, line: LexedLine) -> NodeDecl | None:
        tokens = line.tokens
        kind_tok = tokens[0]
        if kind_tok.type is not TokenType.WORD:
            self.error(
                codes.PARSE_UNEXPECTED_TOKEN,
                "Expected a kind (e.g. 'lambda', 'vpc') at the start of the line.",
                kind_tok.span,
            )
            return None
        if len(tokens) < 2 or tokens[1].type is not TokenType.WORD or "=" in tokens[1].text:  # noqa: PLR2004
            span = tokens[1].span if len(tokens) > 1 else kind_tok.span
            self.error(
                codes.PARSE_EXPECTED_HANDLE,
                f"Expected a handle after '{kind_tok.text}', e.g. '{kind_tok.text} my-name'.",
                span,
            )
            return None
        handle_tok = tokens[1]
        if not is_valid_handle(handle_tok.text):
            self.error(
                codes.PARSE_BAD_HANDLE,
                f"Invalid handle '{handle_tok.text}': use lowercase letters, digits and "
                "'-', starting and ending with a letter or digit.",
                handle_tok.span,
                fix={"replace": _slugify(handle_tok.text)},
            )
            return None
        rest = tokens[2:]
        clauses: dict[str, tuple[str, Span]] = {}
        while (
            len(rest) >= 2  # noqa: PLR2004
            and rest[0].type is TokenType.WORD
            and rest[0].text in (KEYWORD_WAS, KEYWORD_OF)
            and rest[1].type is TokenType.WORD
            and (len(rest) == 2 or rest[2].type is not TokenType.EQUALS)  # noqa: PLR2004
        ):
            keyword, value = rest[0].text, rest[1]
            if keyword in clauses:
                self.error(
                    codes.PARSE_UNEXPECTED_TOKEN,
                    f"'{keyword}' is given more than once.",
                    rest[0].span.to(value.span),
                )
            elif not is_valid_handle(value.text):
                self.error(codes.PARSE_BAD_HANDLE, f"Invalid handle '{value.text}'.", value.span)
            else:
                clauses[keyword] = (value.text, rest[0].span.to(value.span))
            rest = rest[2:]
        attrs = self._attrs(rest)
        was = clauses.get(KEYWORD_WAS)
        owner = clauses.get(KEYWORD_OF)
        return NodeDecl(
            kind=kind_tok.text,
            handle=handle_tok.text,
            attrs=attrs,
            span=line.span,
            kind_span=kind_tok.span,
            handle_span=handle_tok.span,
            was=was[0] if was else None,
            was_span=was[1] if was else None,
            owner=owner[0] if owner else None,
            owner_span=owner[1] if owner else None,
        )

    # -- attributes ------------------------------------------------------------------------------

    def _attrs(self, tokens: list[Token]) -> list[Attr]:
        attrs: list[Attr] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok.type is not TokenType.WORD:
                self.error(
                    codes.PARSE_UNEXPECTED_TOKEN,
                    f"Unexpected '{tok.text}': expected key=value.",
                    tok.span,
                )
                i += 1
                continue
            path = tuple(tok.text.split("."))
            if not all(KEY_SEGMENT_RE.fullmatch(seg) for seg in path):
                self.error(
                    codes.PARSE_BAD_KEY,
                    f"Invalid key '{tok.text}': keys are letters, digits, '_' or '-', "
                    "dotted for nested fields.",
                    tok.span,
                )
                i += 1
                if i < len(tokens) and tokens[i].type is TokenType.EQUALS:
                    i += 2
                continue
            if i + 1 < len(tokens) and tokens[i + 1].type is TokenType.EQUALS:
                equals = tokens[i + 1]
                if (
                    i + 2 >= len(tokens)
                    or tokens[i + 2].type not in (TokenType.WORD, TokenType.STRING, TokenType.JSON)
                    or not _adjacent(equals, tokens[i + 2])
                ):
                    self.error(
                        codes.PARSE_EXPECTED_VALUE,
                        f"Expected a value after '{tok.text}='.",
                        tokens[i + 1].span,
                    )
                    i += 2
                    continue
                value_tok = tokens[i + 2]
                value: Value = (
                    type_word(value_tok.text) if value_tok.type is TokenType.WORD else value_tok.value
                )
                attr = Attr(path, value, tok.span.to(value_tok.span), tok.span, value_tok.span)
                i += 3
            else:
                attr = Attr(path, True, tok.span, tok.span, tok.span)
                i += 1
            if self._conflicts(attrs, attr):
                self.error(
                    codes.PARSE_DUPLICATE_KEY,
                    f"Key '{attr.key}' is set more than once (or conflicts with a nested key).",
                    attr.key_span,
                )
                continue
            attrs.append(attr)
        return attrs

    @staticmethod
    def _conflicts(existing: list[Attr], new: Attr) -> bool:
        for attr in existing:
            shorter = min(len(attr.path), len(new.path))
            if attr.path[:shorter] == new.path[:shorter]:
                return True
        return False

    # -- edges -----------------------------------------------------------------------------------

    def edge(self, line: LexedLine) -> None:
        if line.indent != 0:
            self.error(
                codes.PARSE_EDGE_INDENT,
                "Edges are declared at column 1, not inside a block.",
                line.span,
            )
            return
        self.stack.clear()
        tokens = line.tokens
        shape_ok = (
            len(tokens) >= 5  # noqa: PLR2004
            and tokens[0].type is TokenType.WORD
            and tokens[1].type is TokenType.ARROW
            and tokens[2].type is TokenType.WORD
            and tokens[3].type is TokenType.COLON
            and tokens[4].type is TokenType.WORD
        )
        if not shape_ok:
            self.error(
                codes.PARSE_BAD_EDGE,
                "Expected 'source -> target : intent [actions]'.",
                line.span,
                fix={"example": "orders -> invoices : writes_to [s3:PutObject]"},
            )
            return
        source, target, intent = tokens[0], tokens[2], tokens[4]
        for tok in (source, target):
            if not is_valid_handle(tok.text):
                self.error(codes.PARSE_BAD_HANDLE, f"Invalid handle '{tok.text}'.", tok.span)
                return
        rest = tokens[5:]
        actions: list[str] = []
        actions_span: Span | None = None
        if rest and rest[0].type is TokenType.LBRACKET:
            close = next(
                (k for k, t in enumerate(rest) if t.type is TokenType.RBRACKET),
                None,
            )
            if close is None:
                self.error(codes.PARSE_BAD_EDGE, "Unclosed '[' in the action list.", rest[0].span)
                return
            actions_span = rest[0].span.to(rest[close].span)
            expect_item = True
            for tok in rest[1:close]:
                if expect_item and tok.type in (TokenType.WORD, TokenType.STRING):
                    actions.append(tok.text if tok.type is TokenType.WORD else str(tok.value))
                    expect_item = False
                elif not expect_item and tok.type is TokenType.COMMA:
                    expect_item = True
                else:
                    self.error(
                        codes.PARSE_BAD_EDGE,
                        "Actions are a comma-separated list, e.g. [s3:GetObject, s3:PutObject].",
                        tok.span,
                    )
                    return
            rest = rest[close + 1 :]
        protocol: str | None = None
        port: int | None = None
        if (
            rest
            and rest[0].type is TokenType.WORD
            and (len(rest) == 1 or rest[1].type is not TokenType.EQUALS)
        ):
            parsed = _proto_port(rest[0].text)
            if parsed is None:
                self.error(
                    codes.PARSE_BAD_EDGE,
                    f"Invalid protocol/port '{rest[0].text}': use 'proto:port', 'proto' or ':port'.",
                    rest[0].span,
                )
                return
            protocol, port = parsed
            rest = rest[1:]
        attrs = tuple(self._attrs(rest))
        self.document.edges.append(
            EdgeDecl(
                source=source.text,
                target=target.text,
                intent=intent.text,
                actions=tuple(actions),
                protocol=protocol,
                port=port,
                attrs=attrs,
                span=line.span,
                source_span=source.span,
                target_span=target.span,
                intent_span=intent.span,
                actions_span=actions_span,
            )
        )


def _adjacent(left: Token, right: Token) -> bool:
    """``key=value`` is written without spaces around the value."""
    return left.span.end_line == right.span.line and left.span.end_col == right.span.col


def _proto_port(text: str) -> tuple[str | None, int | None] | None:
    proto, sep, port_text = text.partition(":")
    port: int | None = None
    if sep:
        if not _PORT_RE.fullmatch(port_text) or not 0 < int(port_text) <= 65535:  # noqa: PLR2004
            return None
        port = int(port_text)
    if proto and not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", proto):
        return None
    if not proto and port is None:
        return None
    return (proto or None), port


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:MAX_HANDLE] or "component"
