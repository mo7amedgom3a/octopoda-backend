""".octo abstract syntax tree.

Every node keeps the :class:`Span` of the tokens it came from, so semantic and compile errors can
point at the exact token. Values are already typed (``Value`` = JSON value).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.modules.dsl.domain.diagnostics import Span

Value = Any  # a JSON value: str | int | float | bool | None | list | dict


@dataclass(frozen=True, slots=True)
class Attr:
    """``key=value`` (or a bare ``key`` meaning ``true``). ``path`` is the dotted key split."""

    path: tuple[str, ...]
    value: Value
    span: Span
    key_span: Span
    value_span: Span

    @property
    def key(self) -> str:
        return ".".join(self.path)


@dataclass(slots=True)
class NodeDecl:
    kind: str  # the token as written: an alias (``lambda``) or a type key
    handle: str
    attrs: list[Attr]
    span: Span  # the whole line
    kind_span: Span
    handle_span: Span
    was: str | None = None  # ``was <old-handle>`` rename clause
    was_span: Span | None = None
    owner: str | None = None  # ``of <owner-handle>``: this is a companion of ``owner``
    owner_span: Span | None = None
    children: list[NodeDecl] = field(default_factory=list)
    parent: str | None = None  # parent handle, filled by the parser


@dataclass(frozen=True, slots=True)
class EdgeDecl:
    source: str
    target: str
    intent: str  # as written (may be a coarse alias)
    actions: tuple[str, ...]
    protocol: str | None
    port: int | None
    attrs: tuple[Attr, ...]
    span: Span
    source_span: Span
    target_span: Span
    intent_span: Span
    actions_span: Span | None = None


@dataclass(frozen=True, slots=True)
class Header:
    name: str
    span: Span
    name_span: Span


@dataclass(slots=True)
class Document:
    header: Header | None = None
    roots: list[NodeDecl] = field(default_factory=list)
    edges: list[EdgeDecl] = field(default_factory=list)

    def walk(self) -> list[NodeDecl]:
        """All node declarations, depth-first in source order."""
        out: list[NodeDecl] = []
        stack = list(reversed(self.roots))
        while stack:
            node = stack.pop()
            out.append(node)
            stack.extend(reversed(node.children))
        return out


def attrs_to_overrides(attrs: list[Attr] | tuple[Attr, ...]) -> dict[str, Value]:
    """Fold dotted attrs into a nested overrides dict (``a.b=1`` → ``{"a": {"b": 1}}``).

    Assumes the parser already rejected conflicting paths (``a=1`` + ``a.b=2``).
    """
    out: dict[str, Value] = {}
    for attr in attrs:
        cursor = out
        for segment in attr.path[:-1]:
            nxt = cursor.get(segment)
            if not isinstance(nxt, dict):
                nxt = {}
                cursor[segment] = nxt
            cursor = nxt
        cursor[attr.path[-1]] = attr.value
    return out
