"""Temporal client factory (shared by the API to start workflows and by the worker)."""

from temporalio.client import Client

from app.core.config import Settings

_client: Client | None = None


async def connect_temporal(settings: Settings) -> Client:
    global _client
    _client = await Client.connect(settings.temporal_host, namespace=settings.temporal_namespace)
    return _client


def get_temporal_client() -> Client | None:
    return _client
