"""MCP manifest schema (the JSON-RPC body itself is protocol-shaped, not a Pydantic model)."""

from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class McpManifestOut(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    server: dict[str, str]
    protocol_versions: list[str]
    endpoint: str
    tools: list[dict[str, Any]]
