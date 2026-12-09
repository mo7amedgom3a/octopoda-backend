"""In-memory tool backends, so an agent runtime (mock or LangGraph) runs in a unit test.

``harness()`` returns a real ``ToolBox`` (same allowlist, argument checks, redaction and denial
as production) over fakes, plus a ``RecordingEmitter``. The fakes are deliberately small:

- graph: components/connections in memory; ``validate`` flags ops on unknown targets;
  ``propose`` records the proposal (never applies);
- DSL: prints/parses the indentation grammar (``alias handle key=value``, ``a -> b : intent``)
  and compiles **new** handles/edges into ``component.add`` / ``edge.add`` ops;
- catalog, evidence (findings, estimate, proposal cost), sync health and knowledge are canned.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from app.modules.agents.application.tools import ToolBox, ToolScope
from app.modules.agents.ports.outbound import JsonDict, ToolBackends
from app.shared.authz import ActorContext, Role
from app.shared.vocabulary import ActorRef, ActorType

ALIASES = {
    "vpc": "aws_vpc",
    "subnet": "aws_subnet",
    "lambda": "aws_lambda_function",
    "iam-role": "aws_iam_role",
    "log-group": "aws_cloudwatch_log_group",
    "http-api": "aws_apigatewayv2_api",
    "cloudfront": "aws_cloudfront_distribution",
    "sqs": "aws_sqs_queue",
    "s3": "aws_s3_bucket",
    "rds": "aws_db_instance",
    "aurora": "aws_rds_cluster",
    "aurora-instance": "aws_rds_cluster_instance",
    "db-subnet-group": "aws_db_subnet_group",
    "nat": "aws_nat_gateway",
    "lb": "aws_lb",
    "ec2": "aws_instance",
    "sg": "aws_security_group",
    "sg-rule": "aws_security_group_rule",
    "igw": "aws_internet_gateway",
    "route-table": "aws_route_table",
    "route": "aws_route",
    "route-association": "aws_route_table_association",
    "ec2-connect": "aws_ec2_instance_connect_endpoint",
    "vpc-endpoint": "aws_vpc_endpoint",
    "instance-profile": "aws_iam_instance_profile",
}
KIND_ALIAS = {kind: alias for alias, kind in ALIASES.items()}
_EDGE = re.compile(r"^\s*(\S+)\s+->\s+(\S+)\s*:\s*(\S+)")


def component(handle: str, kind: str, *, parent: str | None = None, **overrides: Any) -> JsonDict:
    """A graph component for ``FakeBackends(components=[...])``; ``parent`` is a handle."""
    return {
        "id": str(uuid4()),
        "handle": handle,
        "name": handle,
        "kind": kind,
        "parentHandle": parent,
        "ownedById": None,
        "overrides": overrides,
    }


@dataclass(slots=True)
class FakeBackends:
    components: list[JsonDict] = field(default_factory=list)
    connections: list[JsonDict] = field(default_factory=list)
    findings: list[JsonDict] = field(default_factory=list)
    estimate: JsonDict | None = None
    revision: int = 1
    proposals: list[JsonDict] = field(default_factory=list)
    repository_result: JsonDict | None = None
    #: The architecture's bound repository (``BoundRepositoryBackend.describe``); ``None`` → unbound.
    bound_result: JsonDict | None = None
    #: What ``sandbox_validate`` / ``sandbox_scan`` report (``verifications`` records the calls).
    verify_result: JsonDict = field(
        default_factory=lambda: {"ok": True, "steps": [], "diagnostics": [], "findings": []}
    )
    verifications: list[JsonDict] = field(default_factory=list)
    verify_results: list[JsonDict] = field(default_factory=list)
    #: What ``propose_changes`` answers instead of creating (e.g. a stale-revision error), once each.
    propose_errors: list[JsonDict] = field(default_factory=list)
    #: ``proposal_graph`` answers: proposal id → ``{revision, components, connections}``.
    proposal_graphs: dict[str, JsonDict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        by_handle = {item["handle"]: item for item in self.components}
        for item in self.components:
            parent = item.pop("parentHandle", None)
            item["parentId"] = by_handle[parent]["id"] if parent in by_handle else item.get("parentId")

    def id_of(self, handle: str) -> str:
        return str(next(item["id"] for item in self.components if item["handle"] == handle))

    # -- GraphBackend ---------------------------------------------------------------------------

    async def graph(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        return {
            "revision": self.revision,
            "components": list(self.components),
            "connections": list(self.connections),
        }

    async def proposal_graph(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID) -> JsonDict | None:
        """``proposal_graphs[str(proposal_id)]`` (a test seeds what the proposal would produce)."""
        found = self.proposal_graphs.get(str(proposal_id))
        return {**found, "proposalId": str(proposal_id)} if found is not None else None

    async def validate(self, org_id: UUID, architecture_id: UUID, ops: Any) -> JsonDict:
        known = {item["id"] for item in self.components}
        issues = [
            {
                "code": "OCTO_FAKE_UNKNOWN_TARGET",
                "message": "unknown target",
                "path": f"/ops/{index}/targetId",
            }
            for index, op in enumerate(ops)
            if op.get("targetId") and op["targetId"] not in known
        ]
        return {"ok": not issues, "currentRevision": self.revision, "issues": issues}

    async def blast_radius(self, org_id: UUID, architecture_id: UUID, component_ids: Any) -> list[str]:
        return sorted(component_ids)

    async def propose(
        self, actor: ActorContext, org_id: UUID, architecture_id: UUID, **draft: Any
    ) -> JsonDict:
        if self.propose_errors:
            return {"error": dict(self.propose_errors.pop(0))}
        key = draft.get("idempotency_key")
        for existing in self.proposals:
            if key is not None and existing.get("idempotency_key") == key:
                return {name: existing[name] for name in ("proposalId", "changeSetId", "status")}
        proposal = {
            "proposalId": str(uuid4()),
            "changeSetId": str(uuid4()),
            "status": "open",
            "actor": actor,
            **draft,
        }
        self.proposals.append(proposal)
        return {key: proposal[key] for key in ("proposalId", "changeSetId", "status")}

    # -- CatalogBackend -------------------------------------------------------------------------

    async def list_kinds(self) -> list[JsonDict]:
        return [
            {"typeKey": kind, "displayName": alias, "allowedParents": []} for alias, kind in ALIASES.items()
        ]

    async def get_kind(self, type_key: str) -> JsonDict | None:
        return (
            {"typeKey": type_key, "allowedParents": [], "connections": []} if type_key in KIND_ALIAS else None
        )

    # -- DslBackend -----------------------------------------------------------------------------

    async def print_head(self, org_id: UUID, architecture_id: UUID, *, name: str) -> JsonDict:
        children: dict[str | None, list[JsonDict]] = {}
        for item in self.components:
            children.setdefault(item.get("parentId"), []).append(item)
        lines = [f"architecture {name}", ""]

        def walk(parent: str | None, depth: int) -> None:
            for item in sorted(children.get(parent, []), key=lambda node: node["handle"]):
                lines.append("  " * depth + f"{KIND_ALIAS.get(item['kind'], item['kind'])} {item['handle']}")
                walk(item["id"], depth + 1)

        walk(None, 0)
        return {"text": "\n".join(lines) + "\n", "revision": self.revision}

    async def parse(self, text: str, *, name: str) -> JsonDict:
        outline, edges, diagnostics = _outline(text)
        return {"ok": not diagnostics, "diagnostics": diagnostics, "components": outline, "edges": edges}

    async def compile(self, org_id: UUID, architecture_id: UUID, text: str, *, name: str) -> JsonDict:
        outline, edges, diagnostics = _outline(text)
        existing = {item["handle"]: item["id"] for item in self.components}
        ops: list[JsonDict] = []
        added: list[str] = []
        for item in outline:
            if item["handle"] in existing:
                continue
            draft: JsonDict = {
                "tempId": f"h:{item['handle']}",
                "handle": item["handle"],
                "kind": item["typeKey"],
                "overrides": item["attrs"],
            }
            if item["parent"]:
                draft["parentId"] = existing.get(item["parent"], f"h:{item['parent']}")
            ops.append({"op": "component.add", "component": draft})
            added.append(item["handle"])
        for edge in edges:
            if edge["source"] in added or edge["target"] in added:
                ops.append(
                    {
                        "op": "edge.add",
                        "edge": {
                            "fromId": existing.get(edge["source"], f"h:{edge['source']}"),
                            "toId": existing.get(edge["target"], f"h:{edge['target']}"),
                            "intent": edge["intent"],
                        },
                    }
                )
        ok = not diagnostics
        return {
            "ok": ok,
            "baseRevision": self.revision,
            "ops": ops if ok else [],
            "diagnostics": diagnostics,
            "summary": {"added": added, "edgesAdded": sum(1 for op in ops if op["op"] == "edge.add")},
        }

    # -- EvidenceBackend / SyncBackend / KnowledgeBackend ---------------------------------------

    async def proposal_cost(self, org_id: UUID, proposal_id: UUID) -> JsonDict | None:
        return {"currentCents": 10_000, "proposedCents": 9_000, "deltaCents": -1_000, "currency": "USD"}

    async def project_health(self, org_id: UUID, project_id: UUID) -> JsonDict:
        return {"status": "healthy", "checkedAt": "2026-12-01T00:00:00Z", "adapters": []}

    async def search(self, query: str, *, limit: int) -> list[JsonDict]:
        return [
            {
                "title": "AWS guidance",
                "url": "https://docs.aws.amazon.com/",
                "snippet": query[:80],
                "score": 1,
            }
        ][:limit]

    async def inspect(self, url: str) -> JsonDict:
        if self.repository_result is None:
            return {
                "error": {
                    "code": "OCTO_AGENT_503_REPOSITORY",
                    "message": "No repository fixture configured",
                }
            }
        return dict(self.repository_result)

    # -- SandboxBackend ------------------------------------------------------------------------

    async def render(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID | None) -> JsonDict:
        lines = [f'resource "{item["kind"]}" "{item["handle"]}" {{}}' for item in self.components]
        text = "\n".join(lines) + "\n"
        return {
            "files": [{"path": "main.tf", "bytes": len(text)}],
            "content": {"main.tf": text},
            "diagnostics": [],
        }

    async def changes(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID) -> JsonDict:
        return {
            "changes": [{"path": "modules/compute/main.tf", "status": "modified", "added": 12, "removed": 0}],
            "files": 6,
        }

    async def verify(
        self,
        actor: ActorContext,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID | None,
        *,
        scan: bool,
        run_id: UUID | None = None,
        on_started: Callable[[], Awaitable[None]] | None = None,
        ops: Sequence[JsonDict] | None = None,
        plan: bool = False,
    ) -> JsonDict:
        self.verifications.append(
            {
                "proposalId": str(proposal_id) if proposal_id else None,
                "scan": scan,
                "runId": run_id,
                "ops": len(ops) if ops is not None else None,
                "plan": plan,
            }
        )
        if on_started is not None:
            await on_started()
        if self.verify_results:  # scripted verdicts, one per call (a failing draft, then a fix)
            return dict(self.verify_results.pop(0))
        result = dict(self.verify_result)
        if scan and not result.get("findings") and "error" not in result:
            # A scan finds what the world's evidence says is wrong (pinned to handles, like Checkov).
            handles = {item["id"]: item["handle"] for item in self.components}
            result["findings"] = [
                {**item, "handle": handles.get(str(item.get("componentId")))}
                for item in self.findings
                if not item.get("orphaned")
            ]
        return result

    def backends(self) -> ToolBackends:
        evidence = _Evidence(self)
        return ToolBackends(
            graph=self,
            catalog=self,
            dsl=self,
            evidence=evidence,
            knowledge=self,
            sync=self,
            sandbox=self,
            repository=self,
            bound_repository=self,
        )

    async def describe(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        return None if self.bound_result is None else dict(self.bound_result)


@dataclass(slots=True)
class _Evidence:
    fake: FakeBackends

    async def findings(self, org_id: UUID, architecture_id: UUID) -> list[JsonDict]:
        return list(self.fake.findings)

    async def estimate(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        return self.fake.estimate

    async def proposal_cost(self, org_id: UUID, proposal_id: UUID) -> JsonDict | None:
        return await self.fake.proposal_cost(org_id, proposal_id)


@dataclass(slots=True)
class RecordingEmitter:
    """``RunEmitter`` + ``ToolChannel``: keeps nodes, tokens and tool calls for assertions."""

    nodes: list[tuple[str, str]] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)
    tool_calls: list[JsonDict] = field(default_factory=list)
    #: ``(kind, call id, data)`` in emission order: tool_call → tool_progress → tool_result.
    events: list[tuple[str, UUID, JsonDict]] = field(default_factory=list)
    cancel: bool = False

    async def node(self, name: str, *, agent: str, detail: JsonDict | None = None) -> None:
        self.nodes.append((agent, name))

    async def token(self, text: str) -> None:
        self.tokens.append(text)

    async def tool_started(self, call_id: UUID, name: str, arguments: JsonDict) -> None:
        self.events.append(("tool_call", call_id, {"tool": name}))

    async def tool_progress(self, call_id: UUID, data: JsonDict) -> None:
        self.events.append(("tool_progress", call_id, data))

    async def tool_finished(self, call_id: UUID, name: str, **record: Any) -> None:
        self.events.append(("tool_result", call_id, {"tool": name}))
        self.tool_calls.append({"tool": name, "id": call_id, **record})

    async def cancelled(self) -> bool:
        return self.cancel


@dataclass(slots=True)
class Harness:
    fake: FakeBackends
    tools: ToolBox
    emit: RecordingEmitter


def harness(fake: FakeBackends | None = None, *, role: Role = Role.ENGINEER) -> Harness:
    fake = fake or FakeBackends()
    emit = RecordingEmitter()
    actor = ActorContext(
        actor=ActorRef(type=ActorType.AGENT, id="octopoda-test", client="test"),
        org_id=uuid4(),
        org_slug="test",
        role=role,
        scopes=frozenset(),
    )
    tools = ToolBox(
        ToolScope(actor.org_id, uuid4(), "test-arch", actor, project_id=uuid4()), fake.backends(), emit
    )
    return Harness(fake=fake, tools=tools, emit=emit)


def _outline(text: str) -> tuple[list[JsonDict], list[JsonDict], list[JsonDict]]:
    outline: list[JsonDict] = []
    edges: list[JsonDict] = []
    diagnostics: list[JsonDict] = []
    stack: list[tuple[int, str]] = []
    for number, line in enumerate(text.split("\n"), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("architecture "):
            continue
        if match := _EDGE.match(line):
            edges.append({"source": match[1], "target": match[2], "intent": match[3], "line": number})
            continue
        indent = len(line) - len(line.lstrip(" "))
        tokens = stripped.split(" ")
        if len(tokens) < 2:  # noqa: PLR2004 - alias + handle
            diagnostics.append(
                {
                    "code": "OCTO_FAKE_PARSE",
                    "message": "expected <kind> <handle>",
                    "severity": "error",
                    "line": number,
                }
            )
            continue
        kind = ALIASES.get(tokens[0], tokens[0] if tokens[0].startswith("aws_") else None)
        if kind is None:
            diagnostics.append(
                {
                    "code": "OCTO_FAKE_UNKNOWN_KIND",
                    "message": f"unknown kind {tokens[0]}",
                    "severity": "error",
                    "line": number,
                }
            )
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        outline.append(
            {
                "handle": tokens[1],
                "kind": tokens[0],
                "typeKey": kind,
                "parent": stack[-1][1] if stack else None,
                "owner": None,
                "line": number,
                "attrs": _attrs(tokens[2:]),
            }
        )
        stack.append((indent, tokens[1]))
    return outline, edges, diagnostics


def _attrs(tokens: list[str]) -> JsonDict:
    attrs: JsonDict = {}
    for token in tokens:
        key, sep, raw = token.partition("=")
        if not sep:
            attrs[key] = True
            continue
        try:
            attrs[key] = json.loads(raw)
        except ValueError:
            attrs[key] = raw
    return attrs


__all__ = ["ALIASES", "FakeBackends", "Harness", "RecordingEmitter", "component", "harness"]
