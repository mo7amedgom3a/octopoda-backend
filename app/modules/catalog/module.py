"""Composition root of the catalog module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.catalog.api.router import router

MODULE = ModuleSpec(
    name="catalog",
    router=router,
)
