"""Temporal client factory (shared by the API to start workflows and by the worker)."""

from temporalio.client import Client

from app.core.config import Settings

_client: Client | None = None


async def connect_temporal(settings: Settings) -> Client:
    """A local Temporal over plain gRPC, or Temporal Cloud (TLS + API key) when
    ``TEMPORAL_API_KEY`` is set."""
    global _client
    host, namespace = settings.temporal_target
    if settings.temporal_cloud and settings.temporal_api_key is not None:
        _client = await Client.connect(
            host, namespace=namespace, api_key=settings.temporal_api_key.get_secret_value(), tls=True
        )
    else:
        _client = await Client.connect(host, namespace=namespace)
    return _client


def get_temporal_client() -> Client | None:
    return _client
