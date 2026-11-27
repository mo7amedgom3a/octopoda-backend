"""Composition root of the git_integration module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.git_integration.api.router import router

MODULE = ModuleSpec(
    name="git_integration",
    router=router,
    # Register Temporal workflows/activities from .workflows here.
    workflows=(),
    activities=(),
)
