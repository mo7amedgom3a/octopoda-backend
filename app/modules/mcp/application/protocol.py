"""Protocol-era handling for the MCP endpoint: negotiation, mirrored headers, result envelopes.

The transport is one stateless ``POST /v1/mcp``. Two eras share it:

- **modern** (``2026-07-28``): every request declares its version in ``_meta`` and mirrors it in
  ``MCP-Protocol-Version``; ``Mcp-Method``/``Mcp-Name`` must match the body; results carry
  ``resultType``. There is no handshake and no session.
- **legacy** (``2025-11-25`` and earlier): the first request is ``initialize``; no per-request
  metadata is required.

Everything here is pure: the router parses HTTP headers, this module validates them against the
JSON-RPC body (or raises :class:`ProtocolError`), and the service dispatches.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Any

from app.modules.mcp.domain.value_objects import (
    CACHE_SCOPE_PRIVATE,
    CACHE_TTL_MS,
    INSTRUCTIONS,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    MODERN_PROTOCOL_VERSION,
    PROTOCOL_VERSIONS,
    SERVER_NAME,
    SERVER_VERSION,
    RpcError,
)

#: Methods whose ``params.name`` (or ``params.uri``) must be mirrored into ``Mcp-Name``.
MIRRORED_NAME_METHODS = frozenset({"tools/call", "resources/read", "prompts/get"})
#: Modern errors that the transport must return as ``400 Bad Request``.
BAD_REQUEST_CODES = frozenset(
    {
        RpcError.PARSE,
        RpcError.INVALID_REQUEST,
        RpcError.HEADER_MISMATCH,
        RpcError.UNSUPPORTED_VERSION,
    }
)
_BASE64_SENTINEL = "=?base64?"


class ProtocolError(Exception):
    """A modern-era transport failure with its HTTP status (400/404 per the transport spec)."""

    def __init__(
        self,
        code: RpcError,
        message: str,
        http_status: int,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.data = data


@dataclass(frozen=True, slots=True)
class ProtocolContext:
    """The era one request is served under."""

    #: The negotiated version; ``None`` for a legacy request that has not opened with initialize.
    version: str | None
    modern: bool
    client: str | None = None

    @classmethod
    def for_message(
        cls,
        message: Any,
        *,
        version_header: str | None,
        method_header: str | None,
        name_header: str | None,
        client_header: str | None,
    ) -> ProtocolContext:
        """Derive the era from the HTTP headers and the body, or raise :class:`ProtocolError`.

        A missing ``MCP-Protocol-Version`` header means a legacy client; a request that opens with
        ``initialize`` is always legacy, even if it sends the header.
        """
        client = _client_from(message) or client_header
        if not isinstance(message, dict) or not isinstance(message.get("method"), str):
            return cls(version=None, modern=False, client=client)
        method: str = message["method"]
        if method == "initialize" or not version_header:
            return cls(version=None, modern=False, client=client)
        if version_header not in PROTOCOL_VERSIONS:
            raise ProtocolError(
                RpcError.UNSUPPORTED_VERSION,
                f"Unsupported protocol version {version_header!r}",
                400,
                {"supported": list(PROTOCOL_VERSIONS), "requested": version_header},
            )
        if version_header != MODERN_PROTOCOL_VERSION:
            # A client on a handshake revision may already send the header (2025-06-18+).
            return cls(version=version_header, modern=False, client=client)

        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        meta = params.get("_meta")
        meta = meta if isinstance(meta, dict) else {}
        body_version = meta.get(META_PROTOCOL_VERSION)
        if body_version != version_header:
            raise ProtocolError(
                RpcError.HEADER_MISMATCH,
                "MCP-Protocol-Version does not match the request body",
                400,
                {"header": version_header, "body": body_version},
            )
        if method_header != method:
            raise ProtocolError(
                RpcError.HEADER_MISMATCH,
                f"Mcp-Method {method_header!r} does not match the body method {method!r}",
                400,
            )
        if method in MIRRORED_NAME_METHODS:
            expected = params.get("name") or params.get("uri")
            if not isinstance(expected, str) or _decode_header(name_header) != expected:
                raise ProtocolError(
                    RpcError.HEADER_MISMATCH,
                    "Mcp-Name does not match the request body",
                    400,
                )
        return cls(version=version_header, modern=True, client=client)

    def result(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Modern results are typed and identify the server; legacy results stay untouched."""
        if not self.modern:
            return payload
        out = dict(payload)
        out.setdefault("resultType", "complete")
        meta = dict(out.get("_meta") or {})
        meta.setdefault(META_SERVER_INFO, {"name": SERVER_NAME, "version": SERVER_VERSION})
        out["_meta"] = meta
        return out

    def http_status(self, code: RpcError) -> int:
        """Error status per the modern transport: 400 for transport/validation, 404 for methods."""
        if not self.modern:
            return 200
        if code == RpcError.METHOD_NOT_FOUND:
            return 404
        return 400 if code in BAD_REQUEST_CODES else 200

    def discovery(self) -> dict[str, Any]:
        """``server/discover``: versions, capabilities and identity (modern or probe)."""
        return {
            "supportedVersions": list(PROTOCOL_VERSIONS),
            "capabilities": {"tools": {"listChanged": False}},
            "instructions": INSTRUCTIONS,
            "ttlMs": CACHE_TTL_MS,
            "cacheScope": CACHE_SCOPE_PRIVATE,
            "_meta": {META_SERVER_INFO: {"name": SERVER_NAME, "version": SERVER_VERSION}},
        }


def _client_from(message: Any) -> str | None:
    """Client name from ``initialize``/``_meta``, if the client named itself."""
    if not isinstance(message, dict):
        return None
    params = message.get("params")
    if not isinstance(params, dict):
        return None
    info = params.get("clientInfo")
    if not isinstance(info, dict):
        meta = params.get("_meta")
        info = meta.get(META_CLIENT_INFO) if isinstance(meta, dict) else None
    name = info.get("name") if isinstance(info, dict) else None
    return name[:64] if isinstance(name, str) and name.strip() else None


def _decode_header(value: str | None) -> str | None:
    """Decode the ``=?base64?…?=`` sentinel the transport uses for non-ASCII header values."""
    if value is None or not (value.startswith(_BASE64_SENTINEL) and value.endswith("?=")):
        return value
    body = value[len(_BASE64_SENTINEL) : -2]
    try:
        return base64.b64decode(body, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None


__all__ = ["MIRRORED_NAME_METHODS", "ProtocolContext", "ProtocolError"]
