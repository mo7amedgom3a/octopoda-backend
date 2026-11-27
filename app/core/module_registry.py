"""Module registry: every bounded context exposes a ModuleSpec from its module.py."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib import import_module
from typing import Any

from fastapi import APIRouter

MODULE_NAMES: tuple[str, ...] = (
    "identity",
    "projects",
    "catalog",
    "warehouse",
    "layout",
    "versions",
    "dsl",
    "terraform",
    "evidence",
    "sync",
    "git_integration",
    "agents",
    "mcp",
    "ui_schema",
    "audit",
)


@dataclass(frozen=True)
class ModuleSpec:
    name: str
    router: APIRouter | None = None
    workflows: Sequence[type] = field(default_factory=tuple)
    activities: Sequence[Callable[..., Any]] = field(default_factory=tuple)


@cache
def load_modules() -> tuple[ModuleSpec, ...]:
    specs: list[ModuleSpec] = []
    for name in MODULE_NAMES:
        module = import_module(f"app.modules.{name}.module")
        specs.append(module.MODULE)
    return tuple(specs)
