"""Collects Temporal workflows and activities from the core and every module."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from app.core.module_registry import load_modules
from app.core.temporal.system import SystemPingWorkflow, ping_activity


def collect_workflows() -> Sequence[type]:
    workflows: list[type] = [SystemPingWorkflow]
    for spec in load_modules():
        workflows.extend(spec.workflows)
    return workflows


def collect_worker_startup() -> Sequence[Callable[[Any, Any], Awaitable[None]]]:
    hooks: list[Callable[[Any, Any], Awaitable[None]]] = []
    for spec in load_modules():
        hooks.extend(spec.worker_startup)
    return hooks


def collect_activities() -> Sequence[Callable[..., Any]]:
    activities: list[Callable[..., Any]] = [ping_activity]
    for spec in load_modules():
        activities.extend(spec.activities)
    return activities
