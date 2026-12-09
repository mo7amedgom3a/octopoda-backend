"""MCP wire-adjacent schemas: the plain manifest and the client setup catalog.

The JSON-RPC body itself is protocol-shaped, not a Pydantic model.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class McpManifestOut(ApiModel):
    server: dict[str, str]
    protocol_versions: list[str]
    endpoint: str
    tools: list[dict[str, Any]]


class McpSnippetOut(ApiModel):
    label: str
    language: str
    #: ``{endpoint}`` and ``{token}`` are placeholders; the API never fills the token.
    code: str


class McpClientOut(ApiModel):
    key: str
    name: str
    kind: str  # cli | ide | hosted
    auth: str  # token
    summary: str
    docs_path: str
    snippets: list[McpSnippetOut]
    notes: list[str]


class McpScopeOut(ApiModel):
    value: str
    label: str
    description: str


class McpSetupOut(ApiModel):
    server: dict[str, str]
    protocol_versions: list[str]
    endpoint_url: str
    transport: str
    auth_modes: list[str]
    scopes: list[McpScopeOut]
    default_scopes: list[str]
    clients: list[McpClientOut]
