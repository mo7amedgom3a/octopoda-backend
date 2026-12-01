"""``ToolProvider`` over the agents module's tool layer (one implementation for all agents)."""

from typing import Any

from app.modules.agents.ports.inbound import AgentToolsPort, ToolInvocation
from app.modules.mcp.ports.outbound import ArchitectureTarget, McpTool, McpToolResult


class AgentToolsProvider:
    def __init__(self, tools: AgentToolsPort) -> None:
        self._tools = tools

    def tools(self) -> tuple[McpTool, ...]:
        return tuple(
            McpTool(
                name=tool.name, description=tool.description, parameters=tool.parameters, writes=tool.writes
            )
            for tool in self._tools.tools()
        )

    async def call(
        self, target: ArchitectureTarget, name: str, arguments: dict[str, Any], *, client: str | None
    ) -> McpToolResult:
        outcome = await self._tools.invoke(
            ToolInvocation(
                actor=target.actor,
                org_id=target.org_id,
                project_id=target.project_id,
                architecture_id=target.architecture_id,
                architecture_slug=target.slug,
                tool=name,
                arguments=arguments,
                origin="mcp",
                client=client,
            )
        )
        return McpToolResult(
            ok=outcome.ok,
            denied=outcome.denied,
            result=outcome.result,
            tool_call_id=outcome.tool_call_id,
            latency_ms=outcome.latency_ms,
        )


__all__ = ["AgentToolsProvider"]
