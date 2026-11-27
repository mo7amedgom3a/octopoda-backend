"""Composition root of the agents module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.agents.api.router import router

MODULE = ModuleSpec(
    name="agents",
    router=router,
    # Register Temporal workflows/activities from .workflows here.
    workflows=(),
    activities=(),
)
