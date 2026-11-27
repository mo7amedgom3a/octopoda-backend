"""Composition root of the sync module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.sync.api.router import router

MODULE = ModuleSpec(
    name="sync",
    router=router,
    # Register Temporal workflows/activities from .workflows here.
    workflows=(),
    activities=(),
)
