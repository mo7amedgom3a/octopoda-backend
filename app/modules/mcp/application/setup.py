"""Setup helpers shared by the route and its tests (pure, no web or database)."""

from __future__ import annotations


def mcp_endpoint_url(*, public_api_url: str | None, api_prefix: str, request_base_url: str) -> str:
    """The absolute MCP endpoint clients must use.

    ``PUBLIC_API_URL`` wins when set (a real host or a tunnel); otherwise the request's base URL
    is right for local development. A trailing API prefix in the configured value is tolerated so
    ``https://host`` and ``https://host/v1`` produce the same URL.
    """
    configured = (public_api_url or "").strip()
    base = (configured or request_base_url).strip().rstrip("/")
    prefix = api_prefix.rstrip("/")
    if prefix and base.endswith(prefix):
        base = base[: -len(prefix)]
    return f"{base}{prefix}/mcp"


__all__ = ["mcp_endpoint_url"]
