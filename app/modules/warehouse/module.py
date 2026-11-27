"""Composition root of the warehouse module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.warehouse.api.router import router

MODULE = ModuleSpec(
    name="warehouse",
    router=router,
)
