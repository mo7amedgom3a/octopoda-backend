"""Composition root of the terraform module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.terraform.api.router import router

MODULE = ModuleSpec(
    name="terraform",
    router=router,
    # Register Temporal workflows/activities from .workflows here.
    workflows=(),
    activities=(),
)
