"""Module registry: every bounded context exposes a ModuleSpec from its module.py."""

from collections.abc import Awaitable, Callable, Sequence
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
    "cost",
    "sync",
    "git_integration",
    "agents",
    "mcp",
    "ui_schema",
    "audit",
    "execution",
    "insights",
)


@dataclass(frozen=True)
class ModuleSpec:
    name: str
    router: APIRouter | None = None
    workflows: Sequence[type] = field(default_factory=tuple)
    activities: Sequence[Callable[..., Any]] = field(default_factory=tuple)
    #: Called once by the worker after it connects to Temporal: ``hook(client, settings)``.
    #: Used for idempotent setup such as registering Temporal Schedules.
    worker_startup: Sequence[Callable[[Any, Any], Awaitable[None]]] = field(default_factory=tuple)


@cache
def load_modules() -> tuple[ModuleSpec, ...]:
    specs: list[ModuleSpec] = []
    for name in MODULE_NAMES:
        module = import_module(f"app.modules.{name}.module")
        specs.append(module.MODULE)
    return tuple(specs)
