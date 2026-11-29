"""Aggregates every module router under the API version prefix (e.g. /v1)."""

from fastapi import APIRouter

from app.api.realtime import router as realtime_router
from app.core.module_registry import load_modules


def build_api_router(prefix: str) -> APIRouter:
    api = APIRouter(prefix=prefix)
    api.include_router(realtime_router)
    for spec in load_modules():
        if spec.router is not None:
            api.include_router(spec.router)
    return api
