"""The A3 design vocabulary: one ``.octo`` declaration (``Decl``) or edge (``Edge``) per line.

Shared by the IaC skill (patch → compile → repair) and the placement resolver (which subnet, which
security group), so neither imports the other.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_BARE = re.compile(r"[A-Za-z0-9_./:@*-]+")
_NUMERIC = re.compile(r"-?\d+(\.\d+)?")


@dataclass(slots=True)
class Decl:
    alias: str
    handle: str
    attrs: dict[str, Any] = field(default_factory=dict)
    parent: str | None = None
    owner: str | None = None  # the `of <owner>` companion clause
    was: str | None = None  # the `was <old-handle>` rename clause

    def line(self) -> str:
        parts = [self.alias, self.handle]
        if self.owner:
            parts += ["of", self.owner]
        if self.was:
            parts += ["was", self.was]
        parts += [fmt_attr(key, value) for key, value in sorted(self.attrs.items())]
        return " ".join(parts)


@dataclass(frozen=True, slots=True)
class Edge:
    source: str
    target: str
    intent: str

    def line(self) -> str:
        return f"{self.source} -> {self.target} : {self.intent}"


def fmt_attr(key: str, value: Any) -> str:
    if value is True:
        return key
    if value is False:
        return f"{key}=false"
    if isinstance(value, (int, float)):
        return f"{key}={value}"
    if isinstance(value, str):
        if _BARE.fullmatch(value) and not _NUMERIC.fullmatch(value) and value not in {"true", "false"}:
            return f"{key}={value}"
        return f"{key}={json.dumps(value)}"
    return f"{key}={json.dumps(value, separators=(',', ':'))}"


__all__ = ["Decl", "Edge", "fmt_attr"]
