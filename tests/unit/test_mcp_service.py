"""MCP service behaviour without a database: eras, manifest, scopes, org-scoped tool, audit."""

import uuid
from typing import Any

from app.modules.mcp.application.protocol import ProtocolContext
from app.modules.mcp.application.services import McpService, McpSettings
from app.modules.mcp.domain.value_objects import MODERN_PROTOCOL_VERSION
from app.modules.mcp.ports.outbound import (
    ArchitectureSummary,
    ArchitectureTarget,
    McpTool,
    McpToolResult,
    OrganizationArchitectures,
)
from app.shared.audit import AuditEntry
from app.shared.authz import ActorContext, Principal
from app.shared.vocabulary import ActorRef, ActorType

SCOPES = frozenset({"arch:read", "arch:propose", "evidence:read"})


class FakeTools:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []

    def tools(self) -> tuple[McpTool, ...]:
        return (
            McpTool("get_architecture", "read", {"type": "object", "properties": {}}, writes=False),
            McpTool("propose_changes", "write", {"type": "object", "properties": {}}, writes=True),
        )

    async def call(
        self, target: ArchitectureTarget, name: str, arguments: dict[str, Any], *, client: str | None
    ) -> McpToolResult:
        self.calls.append((name, arguments, client))
        return McpToolResult(
            ok=name != "propose_changes" or bool(arguments.get("title")),
            denied=False,
            result={"tool": name, "org": str(target.org_id)},
            tool_call_id=uuid.uuid4(),
            latency_ms=3,
        )


class FakeResolver:
    def __init__(self, target: ArchitectureTarget | None) -> None:
        self.target = target

    async def resolve(self, architecture: str) -> ArchitectureTarget | None:
        return self.target if architecture == "arc_live" else None


class FakeCatalog:
    def __init__(self, listings: list[OrganizationArchitectures]) -> None:
        self.listings = listings
        self.seen: list[Principal] = []

    async def list_visible(self, principal: Principal) -> list[OrganizationArchitectures]:
        self.seen.append(principal)
        return self.listings


class FakeAudit:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class FakeProposals:
    def __init__(self) -> None:
        self.store: dict[tuple[uuid.UUID, str], dict[str, Any]] = {}

    async def get(self, org_id: uuid.UUID, key: str) -> dict[str, Any] | None:
        return self.store.get((org_id, key))

    async def put(
        self,
        org_id: uuid.UUID,
        key: str,
        *,
        request_hash: str,
        response: dict[str, Any],
    ) -> None:
        self.store[(org_id, key)] = response


def _org_listing(org_id: uuid.UUID) -> OrganizationArchitectures:
    return OrganizationArchitectures(
        org_id=org_id,
        slug="acme",
        name="Acme",
        architectures=(
            ArchitectureSummary(
                architecture_id="arc_live",
                name="orders",
                project_id="prj_1",
                project_name="Orders",
                region="us-east-1",
                environment="prod",
            ),
        ),
    )


def _service(
    *,
    tools: FakeTools | None = None,
    target: ArchitectureTarget | None = None,
    catalog: FakeCatalog | None = None,
    calls_per_minute: int = 0,
    proposals: FakeProposals | None = None,
) -> tuple[McpService, FakeTools, FakeCatalog, FakeAudit]:
    fake_tools = tools or FakeTools()
    listing = _org_listing(uuid.uuid4())
    fake_catalog = catalog or FakeCatalog([listing])
    audit = FakeAudit()
    service = McpService(
        fake_tools,
        FakeResolver(target),
        fake_catalog,
        audit,
        McpSettings(calls_per_minute=calls_per_minute),
        proposals=proposals,
    )
    return service, fake_tools, fake_catalog, audit


def _target(scopes: frozenset[str] = SCOPES) -> ArchitectureTarget:
    org_id = uuid.uuid4()
    actor = ActorContext(
        actor=ActorRef(type=ActorType.AGENT, id="tok_1", name="claude code", client="claude-code"),
        org_id=org_id,
        org_slug="acme",
        role=None,
        scopes=scopes,
    )
    return ArchitectureTarget(
        actor=actor,
        org_id=org_id,
        project_id=uuid.uuid4(),
        architecture_id=uuid.uuid4(),
        slug="orders",
    )


def _principal(
    scopes: frozenset[str] = SCOPES,
    token_org_id: uuid.UUID | None = None,
    disabled: frozenset[str] = frozenset(),
) -> Principal:
    return Principal(
        actor=ActorRef(type=ActorType.AGENT, id="tok_1", name="claude code"),
        scopes=scopes,
        token_id=uuid.uuid4(),
        token_org_id=token_org_id or uuid.uuid4(),
        disabled_tools=disabled,
    )


def _legacy() -> ProtocolContext:
    return ProtocolContext(version=None, modern=False, client="claude-code")


def _modern() -> ProtocolContext:
    return ProtocolContext(version=MODERN_PROTOCOL_VERSION, modern=True, client="claude-code")


def test_initialize_never_negotiates_a_modern_version() -> None:
    service, _, _, _ = _service()
    result = service.initialize({"protocolVersion": "1999-01-01"})
    assert result["protocolVersion"] == "2025-11-25"
    assert service.initialize({"protocolVersion": "2025-03-26"})["protocolVersion"] == "2025-03-26"


def test_manifest_is_sorted_and_has_no_apply_tool() -> None:
    service, _, _, _ = _service()
    tools = service.manifest(_principal())
    names = [tool["name"] for tool in tools]
    assert names == sorted(names)
    assert "list_architectures" in names
    assert not any("apply" in name for name in names)
    by_name = {tool["name"]: tool for tool in tools}
    assert by_name["get_architecture"]["inputSchema"]["required"] == ["architectureId"]
    assert by_name["list_architectures"]["inputSchema"].get("required", []) == []
    assert by_name["list_architectures"]["_meta"]["securitySchemes"] == [
        {"type": "oauth2", "scopes": ["arch:read"]}
    ]
    assert by_name["get_architecture"]["annotations"]["readOnlyHint"] is True
    assert by_name["propose_changes"]["annotations"]["readOnlyHint"] is False


def test_manifest_hides_tools_outside_the_token_scopes() -> None:
    service, _, _, _ = _service()
    names = {tool["name"] for tool in service.manifest(_principal(frozenset({"arch:read"})))}
    assert "get_architecture" in names and "propose_changes" not in names


async def test_modern_result_is_typed_and_legacy_is_not() -> None:
    service, _, _, _ = _service()
    modern = await service.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        _principal(),
        client="claude-code",
        protocol=_modern(),
    )
    legacy = await service.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        _principal(),
        client="claude-code",
        protocol=_legacy(),
    )
    assert modern is not None and modern["result"]["resultType"] == "complete"
    assert modern["result"]["ttlMs"] == 300_000
    assert modern["result"]["cacheScope"] == "private"
    assert legacy is not None and "resultType" not in legacy["result"]
    assert "ttlMs" not in legacy["result"] and "cacheScope" not in legacy["result"]


async def test_discovery_is_served_in_both_eras() -> None:
    service, _, _, _ = _service()
    for protocol in (_modern(), _legacy()):
        reply = await service.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}},
            _principal(),
            client="opencode",
            protocol=protocol,
        )
        assert reply is not None and MODERN_PROTOCOL_VERSION in reply["result"]["supportedVersions"]


async def test_unknown_method_is_a_jsonrpc_error() -> None:
    service, _, _, _ = _service()
    reply = await service.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "prompts/list", "params": {}},
        _principal(),
        client=None,
        protocol=_modern(),
    )
    assert reply is not None and reply["error"]["code"] == -32601


async def test_architecture_tool_dispatches_and_is_audited() -> None:
    target = _target()
    service, tools, _, audit = _service(target=target)
    reply = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "get_architecture", "arguments": {"architectureId": "arc_live"}},
        },
        _principal(),
        client="claude-code",
        protocol=_legacy(),
    )
    assert reply is not None and reply["result"]["isError"] is False
    assert reply["result"]["_meta"]["toolCallId"].startswith("tcl_")
    assert tools.calls == [("get_architecture", {}, "claude-code")]
    assert len(audit.entries) == 1
    assert audit.entries[0].subject_id == "get_architecture"


async def test_missing_architecture_id_is_invalid_params() -> None:
    service, _, _, _ = _service(target=_target())
    reply = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_architecture", "arguments": {}},
        },
        _principal(),
        client=None,
        protocol=_legacy(),
    )
    assert reply is not None and reply["error"]["code"] == -32602


async def test_unknown_architecture_is_not_found() -> None:
    service, _, _, _ = _service(target=_target())
    reply = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_architecture", "arguments": {"architectureId": "arc_other"}},
        },
        _principal(),
        client=None,
        protocol=_legacy(),
    )
    assert reply is not None and reply["error"]["code"] == -32002


async def test_scope_denial_is_audited_and_forbidden() -> None:
    service, _, _, audit = _service(target=_target(frozenset({"arch:read"})))
    reply = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "propose_changes", "arguments": {"architectureId": "arc_live"}},
        },
        _principal(frozenset({"arch:read"})),
        client=None,
        protocol=_legacy(),
    )
    assert reply is not None and reply["error"]["code"] == -32001
    assert reply["error"]["data"]["scope"] == "arch:propose"
    assert len(audit.entries) == 1 and audit.entries[0].outcome.value == "denied"


async def test_list_architectures_needs_no_architecture_and_is_audited_per_org() -> None:
    listing = _org_listing(uuid.uuid4())
    catalog = FakeCatalog([listing])
    service, _, _, audit = _service(catalog=catalog)
    reply = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_architectures", "arguments": {}},
        },
        _principal(),
        client="claude-code",
        protocol=_legacy(),
    )
    assert reply is not None and reply["result"]["isError"] is False
    organizations = reply["result"]["structuredContent"]["organizations"]
    assert organizations[0]["architectures"][0]["architectureId"] == "arc_live"
    assert organizations[0]["slug"] == "acme"
    assert len(audit.entries) == 1
    assert catalog.seen


async def test_list_architectures_rejects_arguments_and_scope_escalation() -> None:
    service, _, _, _ = _service()
    args = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_architectures", "arguments": {"x": 1}},
        },
        _principal(),
        client=None,
        protocol=_legacy(),
    )
    denied = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_architectures", "arguments": {}},
        },
        _principal(frozenset({"evidence:read"})),
        client=None,
        protocol=_legacy(),
    )
    assert args is not None and args["error"]["code"] == -32602
    assert denied is not None and denied["error"]["code"] == -32001


async def test_rate_limit_applies_per_caller() -> None:
    service, _, _, _ = _service(calls_per_minute=1)
    principal = _principal()
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "list_architectures", "arguments": {}},
    }
    first = await service.handle(message, principal, client=None, protocol=_legacy())
    second = await service.handle(message, principal, client=None, protocol=_legacy())
    assert first is not None and first["result"]["isError"] is False
    assert second is not None and second["error"]["code"] == -32029


async def test_notifications_are_acknowledged_without_a_reply() -> None:
    service, _, _, _ = _service()
    reply = await service.handle(
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        _principal(),
        client=None,
        protocol=_legacy(),
    )
    assert reply is None


async def test_propose_changes_replays_an_identical_retry() -> None:
    proposals = FakeProposals()
    service, tools, _, _ = _service(target=_target(), proposals=proposals)
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "propose_changes",
            "arguments": {
                "architectureId": "arc_live",
                "title": "Add a bucket",
                "ops": [{"op": "component.add"}],
                "baseRevision": 0,
            },
        },
    }
    first = await service.handle(request, _principal(), client="claude-code", protocol=_legacy())
    second = await service.handle(request, _principal(), client="claude-code", protocol=_legacy())

    assert first is not None and second is not None
    assert first["result"]["structuredContent"] == second["result"]["structuredContent"]
    assert second["result"]["_meta"]["replayed"] is True
    assert len(tools.calls) == 1  # the tool layer ran once; the retry was answered from the cache
    assert len(proposals.store) == 1


async def test_a_token_can_switch_tools_off() -> None:
    service, tools, _, _ = _service(target=_target())
    principal = _principal(disabled=frozenset({"propose_changes"}))
    names = {tool["name"] for tool in service.manifest(principal)}
    assert "propose_changes" not in names
    assert "get_architecture" in names

    reply = await service.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "propose_changes",
                "arguments": {"architectureId": "arc_live", "title": "x", "ops": [], "baseRevision": 0},
            },
        },
        principal,
        client=None,
        protocol=_legacy(),
    )
    assert reply is not None and reply["error"]["code"] == -32003
    assert tools.calls == []
