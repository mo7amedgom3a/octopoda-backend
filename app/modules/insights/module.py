"""Composition root of the insights module: router only (read models, no tables, no workflows)."""

from app.core.module_registry import ModuleSpec
from app.modules.insights.api.router import router

MODULE = ModuleSpec(
    name="insights",
    router=router,
)
