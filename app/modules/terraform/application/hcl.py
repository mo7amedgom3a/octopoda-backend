"""A small deterministic HCL writer.

The exporter is schema-driven, so this module is the only place that knows HCL syntax: values,
escaping, block nesting and the alignment `terraform fmt` would apply anyway (we emit canonical
bytes so ``fmt -check`` passes without rewriting anything, and the exported artifact is exactly what
was hashed).

References are :class:`Raw` expressions — the caller decides what is a literal and what is a
reference; the writer never quotes a ``Raw``.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

INDENT = "  "


@dataclass(frozen=True, slots=True)
class Raw:
    """An HCL expression emitted verbatim (a reference, a function call, ``var.x``)."""

    expression: str


def escape(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    # `${`/`%{` start interpolation/directives inside an HCL string.
    return escaped.replace("${", "$${").replace("%{", "%%{")


def literal(value: Any) -> str:  # noqa: PLR0911 - one branch per HCL value type
    if isinstance(value, Raw):
        return value.expression
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return f'"{escape(value)}"'
    if isinstance(value, Mapping):
        return _object(value)
    if isinstance(value, Sequence):
        return "[" + ", ".join(literal(item) for item in value) + "]"
    raise TypeError(f"cannot render {type(value).__name__} as HCL")


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def _key(name: str) -> str:
    return name if _IDENTIFIER.match(name) else f'"{escape(name)}"'


def _object(value: Mapping[str, Any]) -> str:
    """HCL object literal: one entry per line, keys aligned (what `terraform fmt` produces)."""
    if not value:
        return "{}"
    entries = [(name, _key(name), value[name]) for name in sorted(value)]
    width = max(len(rendered) for _, rendered, _ in entries)
    lines = ["{"]
    for _, rendered_key, item in entries:
        rendered = literal(item)
        first, *rest = rendered.split("\n")
        lines.append(f"{INDENT}{rendered_key.ljust(width)} = {first}")
        for extra in rest:
            lines.append(f"{INDENT}{extra}")
    lines.append("}")
    return "\n".join(lines)


class Body:
    """Ordered attributes, nested blocks and raw lines, rendered fmt-canonically."""

    def __init__(self) -> None:
        self._items: list[tuple[str, str, Any]] = []

    def attribute(self, name: str, value: Any) -> "Body":
        if value is None:
            return self
        self._items.append(("attr", name, value))
        return self

    def attributes(self, values: Mapping[str, Any]) -> "Body":
        for name in sorted(values):
            self.attribute(name, values[name])
        return self

    def block(self, name: str, body: "Body") -> "Body":
        self._items.append(("block", name, body))
        return self

    def line(self, text: str) -> "Body":
        self._items.append(("line", text, None))
        return self

    def blank(self) -> "Body":
        if self._items and self._items[-1][0] != "blank":
            self._items.append(("blank", "", None))
        return self

    def render(self, indent: int = 0) -> list[str]:
        pad = INDENT * indent
        lines: list[str] = []
        group: list[tuple[str, Any]] = []

        def flush() -> None:
            if not group:
                return
            width = max(len(name) for name, _ in group)
            for name, value in group:
                rendered = literal(value)
                first, *rest = rendered.split("\n")
                if rest:
                    # fmt does not align an attribute whose value spans lines; it also ends the
                    # current alignment group there.
                    lines.append(f"{pad}{name} = {first}")
                else:
                    lines.append(f"{pad}{name.ljust(width)} = {first}")
                for extra in rest:
                    lines.append(f"{pad}{extra}")
            group.clear()

        for kind, name, value in self._items:
            if kind == "attr":
                if "\n" in literal(value):
                    flush()
                    rendered = literal(value)
                    first, *rest = rendered.split("\n")
                    lines.append(f"{pad}{name} = {first}")
                    for extra in rest:
                        lines.append(f"{pad}{extra}")
                    continue
                group.append((name, value))
                continue
            flush()
            if kind == "blank":
                lines.append("")
            elif kind == "line":
                lines.append(f"{pad}{name}" if name else "")
            else:
                lines.append(f"{pad}{name} {{")
                lines.extend(value.render(indent + 1))
                lines.append(f"{pad}}}")
        flush()
        return lines


def block(name: str, body: Body, *, labels: Sequence[str] = (), indent: int = 0) -> list[str]:
    pad = INDENT * indent
    head = " ".join([name, *(f'"{escape(label)}"' for label in labels)])
    lines = [f"{pad}{head} {{"]
    lines.extend(body.render(indent + 1))
    lines.append(f"{pad}}}")
    return lines


def comment(text: str, *, indent: int = 0) -> str:
    pad = INDENT * indent
    return "\n".join(f"{pad}# {line}" for line in text.splitlines())


def document(lines: Sequence[str]) -> str:
    """Join a file, normalising blank lines and ending with exactly one newline."""
    collapsed: list[str] = []
    for line in lines:
        stripped = line.rstrip()
        if not stripped and (not collapsed or not collapsed[-1]):
            continue
        collapsed.append(stripped)
    while collapsed and not collapsed[-1]:
        collapsed.pop()
    return "\n".join(collapsed) + "\n"


__all__ = ["INDENT", "Body", "Raw", "block", "comment", "document", "escape", "literal"]
