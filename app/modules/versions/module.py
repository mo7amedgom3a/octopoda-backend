"""Composition root of the versions module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.versions.api.router import router

MODULE = ModuleSpec(
    name="versions",
    router=router,
    # Register Temporal workflows/activities from .workflows here.
    workflows=(),
    activities=(),
)
