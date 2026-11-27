"""Composition root of the projects module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.projects.api.router import router

MODULE = ModuleSpec(
    name="projects",
    router=router,
)
