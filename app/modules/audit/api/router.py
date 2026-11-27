"""FastAPI APIRouter for the audit module (mounted under the API version prefix)."""

from fastapi import APIRouter

router = APIRouter(tags=["audit"])
