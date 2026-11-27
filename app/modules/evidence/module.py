"""Composition root of the evidence module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.evidence.api.router import router

MODULE = ModuleSpec(
    name="evidence",
    router=router,
    # Register Temporal workflows/activities from .workflows here.
    workflows=(),
    activities=(),
)
