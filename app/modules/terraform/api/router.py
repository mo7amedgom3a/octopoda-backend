"""FastAPI APIRouter for the terraform module (mounted under the API version prefix)."""

from fastapi import APIRouter

router = APIRouter(tags=["terraform"])
