"""Composition root of the ui_schema module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.ui_schema.api.router import router

MODULE = ModuleSpec(
    name="ui_schema",
    router=router,
)
