"""``DslBackend`` over the dsl module's inbound port (print, parse, compile — never apply)."""

from uuid import UUID

from app.modules.agents.ports.outbound import JsonDict
from app.modules.dsl.ports.inbound import DiagnosticDTO, DslPort


class DslToolBackend:
    def __init__(self, dsl: DslPort) -> None:
        self._dsl = dsl

    async def print_head(self, org_id: UUID, architecture_id: UUID, *, name: str) -> JsonDict:
        printed = await self._dsl.print_head(org_id, architecture_id, architecture_name=name)
        return {"text": printed.text, "revision": printed.revision}

    async def parse(self, text: str, *, name: str) -> JsonDict:
        result = await self._dsl.parse(text, architecture_name=name)
        return {
            "ok": result.ok,
            "diagnostics": [_diagnostic(item) for item in result.diagnostics],
            "components": [
                {
                    "handle": item.handle,
                    "kind": item.kind,
                    "typeKey": item.type_key,
                    "parent": item.parent,
                    "owner": item.owner,
                    "line": item.line,
                }
                for item in result.components
            ],
            "edges": [
                {"source": edge.source, "target": edge.target, "intent": edge.intent, "line": edge.line}
                for edge in result.edges
            ],
        }

    async def compile(self, org_id: UUID, architecture_id: UUID, text: str, *, name: str) -> JsonDict:
        result = await self._dsl.compile(org_id, architecture_id, text, architecture_name=name)
        summary = result.summary
        return {
            "ok": result.ok,
            "baseRevision": result.base_revision,
            "ops": list(result.ops),
            "diagnostics": [_diagnostic(item) for item in result.diagnostics],
            "summary": {
                "added": list(summary.added),
                "updated": list(summary.updated),
                "removed": list(summary.removed),
                "reparented": list(summary.reparented),
                "edgesAdded": summary.edges_added,
                "edgesRemoved": summary.edges_removed,
            },
        }


def _diagnostic(item: DiagnosticDTO) -> JsonDict:
    return {"code": item.code, "message": item.message, "severity": item.severity, "line": item.line}


__all__ = ["DslToolBackend"]
