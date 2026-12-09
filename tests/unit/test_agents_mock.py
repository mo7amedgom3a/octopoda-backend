"""Agents: tool policy, redaction, mock intents, .octo patching, reviewer gate (no database)."""

from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.agents.application.catalog import AGENT_SPECS, route
from app.modules.agents.application.skills.base import Draft, SkillContext, update_op
from app.modules.agents.application.skills.iac import Decl, Edge, fmt_attr, patch, plan, repair
from app.modules.agents.application.skills.intent import parse
from app.modules.agents.application.skills.reviewer import finalize, merge
from app.modules.agents.application.tools import (
    ERROR_DENIED,
    TOOL_NAMES,
    RunCancelledError,
    ToolBox,
    ToolScope,
)
from app.modules.agents.domain.redaction import redact, truncate
from app.modules.agents.mock.runtime import MockRuntime
from app.modules.agents.ports.outbound import AgentRequest, ToolBackends
from app.shared.authz import ActorContext
from app.shared.vocabulary import ActorRef, ActorType

# --- tool layer --------------------------------------------------------------------------------


class Channel:
    def __init__(self, cancelled: bool = False) -> None:
        self.records: list[dict[str, Any]] = []
        self.is_cancelled = cancelled

    async def tool_started(self, call_id: UUID, name: str, arguments: dict[str, Any]) -> None:
        return None

    async def tool_progress(self, call_id: UUID, data: dict[str, Any]) -> None:
        return None

    async def tool_finished(self, call_id: UUID, name: str, **record: Any) -> None:
        self.records.append({"tool": name, **record})

    async def cancelled(self) -> bool:
        return self.is_cancelled


class Graph:
    def __init__(self) -> None:
        self.proposed: list[dict[str, Any]] = []

    async def graph(self, org_id: UUID, architecture_id: UUID) -> dict[str, Any]:
        return {"revision": 4, "components": [], "connections": []}

    async def validate(self, org_id: UUID, architecture_id: UUID, ops: Any) -> dict[str, Any]:
        return {"ok": True, "currentRevision": 4, "issues": []}

    async def blast_radius(self, org_id: UUID, architecture_id: UUID, ids: Any) -> list[str]:
        return []

    async def propose(
        self, actor: ActorContext, org_id: UUID, architecture_id: UUID, **draft: Any
    ) -> dict[str, Any]:
        self.proposed.append({"actor": actor, **draft})
        return {"proposalId": str(uuid4()), "changeSetId": str(uuid4()), "status": "open"}


def toolbox(channel: Channel, graph: Graph | None = None) -> ToolBox:
    actor = ActorContext(
        actor=ActorRef(type=ActorType.AGENT, id="octopoda-iac"),
        org_id=uuid4(),
        org_slug="acme",
        role=None,
        scopes=frozenset(),
    )
    backends = ToolBackends(graph=graph or Graph(), catalog=None, dsl=None, evidence=None, knowledge=None)  # type: ignore[arg-type]
    return ToolBox(ToolScope(uuid4(), uuid4(), "orders", actor), backends, channel)


@pytest.mark.asyncio
async def test_unknown_and_apply_tools_are_denied_and_recorded() -> None:
    channel = Channel()
    tools = toolbox(channel)
    for name in ("apply_changes", "terraform_apply", "delete_cloud_resource"):
        result = await tools.call(name, ops=[])
        assert result["error"]["code"] == ERROR_DENIED
    assert [record["denied"] for record in channel.records] == [True, True, True]
    assert not any("apply" in name or "delete" in name for name in TOOL_NAMES)


@pytest.mark.asyncio
async def test_propose_runs_as_the_agent_and_arguments_are_checked() -> None:
    channel, graph = Channel(), Graph()
    tools = toolbox(channel, graph)
    bad = await tools.call("propose_changes", title="x", ops=[], baseRevision=1)
    assert "error" in bad
    wrong = await tools.call("validate_changes", operations=[])  # unknown argument
    assert wrong["error"]["code"] == "OCTO_AGENT_422_TOOL_ARGUMENTS"
    ok = await tools.call("propose_changes", title="Add queue", ops=[{"op": "x"}], baseRevision=4)
    assert "proposalId" in ok and graph.proposed[0]["actor"].actor.type == ActorType.AGENT
    assert [record["ok"] for record in channel.records] == [False, False, True]


@pytest.mark.asyncio
async def test_a_cancelled_run_stops_at_the_next_tool_call() -> None:
    with pytest.raises(RunCancelledError):
        await toolbox(Channel(cancelled=True)).call("get_architecture")


def test_redaction_masks_secrets_accounts_and_keys() -> None:
    cleaned = redact(
        {
            "role": "arn:aws:iam::123456789012:role/app",
            "key": "AKIAABCDEFGHIJKLMNOP",
            "db_password": "hunter2",
            "nested": [{"apiToken": "x"}],
            "cidr": "10.0.0.0/16",
        }
    )
    assert cleaned == {
        "role": "arn:aws:iam::***:role/app",
        "key": "***",
        "db_password": "***",
        "nested": [{"apiToken": "***"}],
        "cidr": "10.0.0.0/16",
    }
    assert truncate({"a": "x" * 100}, max_bytes=40)["truncated"] is True


# --- intents and routing -----------------------------------------------------------------------


def test_intents_route_to_the_right_specialists() -> None:
    build = parse("Add a lambda for orders that reads an SQS queue with a DLQ and writes to S3")
    assert build.wants == {"function", "queue", "dlq", "bucket"} and build.base == "orders"
    assert build.change and not build.question and route(build) == ["iac", "advisor"]
    prod = parse("Make it production-ready for 2k rps")
    assert prod.production and route(prod) == ["security", "cost", "advisor"]
    question = parse("What does my architecture cost?")
    assert question.question and question.cost and not question.builds
    assert parse("harden security").security


def test_agent_catalog_matches_the_backlog() -> None:
    assert [spec.code for spec in AGENT_SPECS] == [
        "A1",
        "A2",
        "A3",
        "A4",
        "A5",
        "A6",
        "A6+",  # assess: A4 + A5 + A8 + A6 over one proposal (git onboarding)
        "A7",
        "A8",
        "A9",
        "A10",
    ]
    for spec in AGENT_SPECS:
        assert set(spec.tools) <= TOOL_NAMES, spec.kind


# --- .octo patching ----------------------------------------------------------------------------

HEAD = """architecture orders

s3 invoices bucket=invoices
vpc main cidr_block=10.0.0.0/16
  subnet private-a cidr_block=10.0.1.0/24
  subnet public-a cidr_block=10.0.2.0/24

orders -> invoices : reads_writes
"""
COMPONENTS = [
    {"handle": "invoices", "kind": "aws_s3_bucket"},
    {"handle": "main", "kind": "aws_vpc"},
    {"handle": "private-a", "kind": "aws_subnet"},
    {"handle": "public-a", "kind": "aws_subnet"},
]


def test_plan_places_resources_under_valid_parents_with_unique_handles() -> None:
    decls, edges = plan(parse("add a database and a function for invoices and a bucket"), COMPONENTS)
    by_alias = {decl.alias: decl for decl in decls}
    assert by_alias["lambda"].parent == "private-a"  # private subnet preferred
    assert by_alias["db-subnet-group"].parent == "private-a"
    assert by_alias["rds"].parent == by_alias["db-subnet-group"].handle
    assert by_alias["s3"].handle == "invoices-bucket"
    assert {edge.intent for edge in edges} == {"reads_writes"}
    fresh, links = plan(parse("add a function"), [])
    assert [decl.alias for decl in fresh] == ["vpc", "subnet", "lambda", "sg"]  # builds a network first
    sg = fresh[-1]
    assert sg.parent == fresh[0].handle  # the security group lives in the function's VPC
    assert (fresh[2].handle, sg.handle, "secured_by") in {(e.source, e.target, e.intent) for e in links}


def test_patch_inserts_children_with_indentation_and_tops_before_edges() -> None:
    decls = [
        Decl("lambda", "orders-fn", {"runtime": "python3.13", "architectures": ["arm64"]}, "private-a"),
        Decl("sqs", "orders-queue", {"visibility_timeout_seconds": 180}),
    ]
    text, added = patch(HEAD, decls, [Edge("orders-queue", "orders-fn", "triggers")], {"private-a": 5})
    lines = text.splitlines()
    assert lines[5] == '    lambda orders-fn architectures=["arm64"] runtime=python3.13'
    assert lines.index("sqs orders-queue visibility_timeout_seconds=180") < lines.index(
        "orders -> invoices : reads_writes"
    )
    assert lines[-1] == "orders-queue -> orders-fn : triggers"
    assert "orders-queue -> orders-fn : triggers" in added


def test_repair_drops_only_added_lines_and_their_edges() -> None:
    decls = [Decl("sqs", "bad-queue", {"x": 1})]
    edges = [Edge("bad-queue", "orders", "triggers")]
    text, added = patch(HEAD, decls, edges, {})
    bad_line = text.splitlines().index("sqs bad-queue x=1") + 1
    fixed, removed = repair(text, [{"line": bad_line}, {"line": 3}], added)
    assert "bad-queue" not in fixed and "s3 invoices bucket=invoices" in fixed  # line 3 is the person's
    assert removed == {"sqs bad-queue x=1", "bad-queue -> orders : triggers"}


def test_attribute_formatting() -> None:
    assert fmt_attr("multi_az", True) == "multi_az"
    assert fmt_attr("force_destroy", False) == "force_destroy=false"
    assert fmt_attr("engine_version", "16.4") == 'engine_version="16.4"'
    assert fmt_attr("description", "two words") == 'description="two words"'
    assert fmt_attr("tracing_config", [{"mode": "Active"}]) == 'tracing_config=[{"mode":"Active"}]'


# --- reviewer gate -----------------------------------------------------------------------------


class ScriptedTools:
    """Validation fails for one op path, then passes; records the proposal."""

    specs = ()

    def __init__(self, bad_path: str | None) -> None:
        self.bad_path = bad_path
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        self.calls.append((name, arguments))
        if name == "validate_changes":
            ops = arguments["ops"]
            bad = [i for i, op in enumerate(ops) if op.get("path") == self.bad_path]
            issues = [
                {"code": "OCTO_WH_SCHEMA", "message": "not in schema", "path": f"/ops/{i}/value"} for i in bad
            ]
            return {"ok": not bad, "issues": issues}
        if name == "get_blast_radius":
            return {"count": 1}
        if name == "propose_changes":
            return {"proposalId": str(uuid4())}
        if name == "get_proposal_impact":
            return {"currentCents": 1000, "proposedCents": 900, "deltaCents": -100}
        return {"revision": 2, "components": []}


class Emit:
    async def node(self, name: str, *, agent: str, detail: Any = None) -> None:
        return None

    async def token(self, text: str) -> None:
        return None


def context(tools: ScriptedTools) -> SkillContext:
    return SkillContext(
        request=AgentRequest(agent="security", text="fix", architecture="orders"), tools=tools, emit=Emit()
    )


@pytest.mark.asyncio
async def test_reviewer_drops_invalid_ops_and_their_notes_then_proposes_once() -> None:
    tools = ScriptedTools(bad_path="/overrides/nope")
    draft = Draft(
        "security",
        ops=[update_op("c1", "nope", 1), update_op("c2", "multi_az", True)],
        notes=["bad fix", "good fix"],
        op_notes={0: "bad fix", 1: "good fix"},
        base_revision=2,
    )
    ctx = context(tools)
    proposal = await finalize(ctx, [draft], title="Security fixes", agent="security")
    assert proposal is not None
    assert ctx.report["notes"] == ["good fix"]
    assert ctx.report["review"]["dropped"] == ["bad fix — OCTO_WH_SCHEMA: not in schema"]
    assert ctx.report["cost"]["deltaCents"] == -100
    proposals = [args for name, args in tools.calls if name == "propose_changes"]
    assert len(proposals) == 1 and len(proposals[0]["ops"]) == 1 and proposals[0]["baseRevision"] == 2


@pytest.mark.asyncio
async def test_unrequested_removals_are_blocked() -> None:
    ctx = context(ScriptedTools(bad_path="/never"))
    removal = Draft(
        "iac", ops=[{"op": "component.remove", "targetId": "c1"}], notes=["remove"], op_notes={0: "remove"}
    )
    assert await finalize(ctx, [removal], title="x", agent="iac") is None
    assert "1 removal(s) were not requested" in ctx.report["review"]["dropped"][0]


def test_merge_keeps_the_first_update_per_target_and_path() -> None:
    first = Draft("security", ops=[update_op("c1", "multi_az", True)], op_notes={0: "security"})
    second = Draft(
        "advisor", ops=[update_op("c1", "multi_az", True), update_op("c1", "backup_retention_period", 7)]
    )
    assert [note for _, note in merge([first, second])] == ["security", None]


@pytest.mark.asyncio
async def test_runtime_chat_answers_without_proposing() -> None:
    tools = ScriptedTools(bad_path="/never")
    outcome = await MockRuntime().run(
        AgentRequest(agent="chat", text="what is in my architecture?", architecture="orders"), tools, Emit()
    )
    assert outcome.proposal_id is None and "components at revision 2" in outcome.reply
    assert not any(name == "propose_changes" for name, _ in tools.calls)
