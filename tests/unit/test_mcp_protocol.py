"""Protocol-era rules: legacy handshakes, modern per-request metadata, headers and envelopes."""

import base64
import json

import pytest

from app.modules.mcp.application.protocol import ProtocolContext, ProtocolError
from app.modules.mcp.domain.value_objects import (
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    MODERN_PROTOCOL_VERSION,
    RpcError,
)


def _modern(method: str, *, params: dict, name: str | None = None) -> dict:
    body_params = {"_meta": {META_PROTOCOL_VERSION: MODERN_PROTOCOL_VERSION}, **params}
    headers = {"version": MODERN_PROTOCOL_VERSION, "method": method, "name": name}
    return ProtocolContext.for_message(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": body_params},
        version_header=headers["version"],
        method_header=headers["method"],
        name_header=headers["name"],
        client_header=None,
    )


def test_legacy_without_header_stays_legacy() -> None:
    context = ProtocolContext.for_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        version_header=None,
        method_header=None,
        name_header=None,
        client_header="curl",
    )
    assert context.modern is False and context.version is None
    assert context.client == "curl"


def test_initialize_is_always_legacy() -> None:
    context = ProtocolContext.for_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": MODERN_PROTOCOL_VERSION, "clientInfo": {"name": "probe"}},
        },
        version_header=MODERN_PROTOCOL_VERSION,
        method_header="initialize",
        name_header=None,
        client_header=None,
    )
    assert context.modern is False and context.client == "probe"


def test_legacy_client_may_send_the_version_header() -> None:
    context = ProtocolContext.for_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        version_header="2025-06-18",
        method_header=None,
        name_header=None,
        client_header=None,
    )
    assert context.modern is False and context.version == "2025-06-18"


def test_modern_tools_list_carries_version_and_client() -> None:
    context = _modern(
        "tools/list",
        params={"clientInfo": {"name": "opencode", "version": "2"}},
    )
    assert context.modern is True and context.version == MODERN_PROTOCOL_VERSION
    assert context.client == "opencode"


def test_modern_tools_call_requires_and_accepts_a_mirrored_name() -> None:
    context = _modern(
        "tools/call",
        params={"name": "get_architecture", "arguments": {"architectureId": "arc_1"}},
        name="get_architecture",
    )
    assert context.modern is True


def test_base64_mcp_name_is_decoded() -> None:
    encoded = base64.b64encode(b"get_architecture").decode()
    context = _modern(
        "tools/call",
        params={"name": "get_architecture", "arguments": {"architectureId": "arc_1"}},
        name=f"=?base64?{encoded}?=",
    )
    assert context.modern is True


@pytest.mark.parametrize("missing", ["name"])
def test_modern_tools_call_without_mcp_name_is_rejected(missing: str) -> None:
    with pytest.raises(ProtocolError) as failure:
        _modern(
            "tools/call",
            params={"name": "get_architecture", "arguments": {}},
            name=None,
        )
    assert failure.value.code is RpcError.HEADER_MISMATCH
    assert failure.value.http_status == 400


def test_unsupported_version_lists_supported_versions() -> None:
    with pytest.raises(ProtocolError) as failure:
        ProtocolContext.for_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            version_header="1900-01-01",
            method_header="tools/list",
            name_header=None,
            client_header=None,
        )
    assert failure.value.code is RpcError.UNSUPPORTED_VERSION
    assert failure.value.http_status == 400
    assert MODERN_PROTOCOL_VERSION in failure.value.data["supported"]


def test_header_and_body_versions_must_match() -> None:
    with pytest.raises(ProtocolError) as failure:
        ProtocolContext.for_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": {META_PROTOCOL_VERSION: "2025-06-18"}},
            },
            version_header=MODERN_PROTOCOL_VERSION,
            method_header="tools/list",
            name_header=None,
            client_header=None,
        )
    assert failure.value.code is RpcError.HEADER_MISMATCH


def test_mcp_method_must_match_the_body() -> None:
    with pytest.raises(ProtocolError) as failure:
        ProtocolContext.for_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": {META_PROTOCOL_VERSION: MODERN_PROTOCOL_VERSION}},
            },
            version_header=MODERN_PROTOCOL_VERSION,
            method_header="tools/call",
            name_header=None,
            client_header=None,
        )
    assert failure.value.code is RpcError.HEADER_MISMATCH


def test_result_envelope_is_modern_only_and_keeps_existing_meta() -> None:
    modern = _modern("tools/list", params={})
    legacy = ProtocolContext(version=None, modern=False)

    assert modern.result({"tools": []}) == {
        "tools": [],
        "resultType": "complete",
        "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "octopoda", "version": "0.2.0"}},
    }
    assert legacy.result({"tools": []}) == {"tools": []}
    merged = modern.result({"content": [], "_meta": {"toolCallId": "tc_1"}})
    assert merged["_meta"]["toolCallId"] == "tc_1"  # type: ignore[index]
    assert "io.modelcontextprotocol/serverInfo" in merged["_meta"]  # type: ignore[operator]


def test_error_status_mapping() -> None:
    modern = _modern("tools/list", params={})
    legacy = ProtocolContext(version=None, modern=False)

    assert modern.http_status(RpcError.METHOD_NOT_FOUND) == 404
    assert modern.http_status(RpcError.HEADER_MISMATCH) == 400
    assert modern.http_status(RpcError.INVALID_PARAMS) == 200
    assert modern.http_status(RpcError.FORBIDDEN) == 200
    assert legacy.http_status(RpcError.METHOD_NOT_FOUND) == 200


def test_discovery_lists_every_supported_version() -> None:
    result = _modern("server/discover", params={}).discovery()
    assert result["supportedVersions"][0] == MODERN_PROTOCOL_VERSION
    assert "2025-11-25" in result["supportedVersions"]
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert json.dumps(result)  # JSON-serializable


def test_client_info_extension_is_honoured() -> None:
    explicit = ProtocolContext.for_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {
                "_meta": {
                    META_PROTOCOL_VERSION: MODERN_PROTOCOL_VERSION,
                    META_CLIENT_INFO: {"name": "claude-code"},
                }
            },
        },
        version_header=MODERN_PROTOCOL_VERSION,
        method_header="tools/list",
        name_header=None,
        client_header=None,
    )
    assert explicit.client == "claude-code"
