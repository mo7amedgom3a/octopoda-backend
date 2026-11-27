"""Composition root of the dsl module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.dsl.api.router import router

MODULE = ModuleSpec(
    name="dsl",
    router=router,
)
