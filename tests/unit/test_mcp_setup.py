"""The absolute MCP endpoint shown to clients (PUBLIC_API_URL wins, localhost is a fallback)."""

from app.modules.mcp.application.setup import mcp_endpoint_url


def test_public_api_url_wins() -> None:
    assert (
        mcp_endpoint_url(
            public_api_url="https://mcp.example.com",
            api_prefix="/v1",
            request_base_url="http://127.0.0.1:8000/",
        )
        == "https://mcp.example.com/v1/mcp"
    )


def test_a_trailing_api_prefix_is_tolerated() -> None:
    assert (
        mcp_endpoint_url(
            public_api_url="https://mcp.example.com/v1/",
            api_prefix="/v1",
            request_base_url="http://127.0.0.1:8000/",
        )
        == "https://mcp.example.com/v1/mcp"
    )


def test_blank_public_url_falls_back_to_the_request() -> None:
    assert (
        mcp_endpoint_url(
            public_api_url="  ",
            api_prefix="/v1",
            request_base_url="http://testserver/",
        )
        == "http://testserver/v1/mcp"
    )


def test_custom_prefix_is_honoured() -> None:
    assert (
        mcp_endpoint_url(
            public_api_url="https://api.example.com",
            api_prefix="/api/v2",
            request_base_url="http://testserver/",
        )
        == "https://api.example.com/api/v2/mcp"
    )
