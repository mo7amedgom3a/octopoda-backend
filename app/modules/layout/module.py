"""Composition root of the layout module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.layout.api.router import router

MODULE = ModuleSpec(
    name="layout",
    router=router,
)
