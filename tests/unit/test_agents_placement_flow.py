"""The placement conversation: "add an EC2 instance" → public or private? (private recommended) →
private: how will you connect? → a design that does exactly that. Questions and effects come from
the real catalog definitions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.modules.agents.application import placement_questions as pq
from app.modules.agents.application.skills import iac
from app.modules.agents.application.skills.base import SkillContext
from app.modules.agents.application.skills.decls import Decl
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.ports.outbound import AgentRequest, JsonDict
from app.modules.agents.testing import harness
from app.modules.agents.testing.fake_llm import ScriptedRouter
from app.modules.agents.testing.fakes import FakeBackends, component
from app.modules.catalog.application.catalog_set import assemble_all, load_catalog_set
from scripts.catalog_schema import load_kinds_file

ROOT = Path(__file__).resolve().parents[2]


def _catalog() -> dict[str, Any]:
    kinds = load_kinds_file(ROOT / "catalog" / "aws" / "kinds.yaml")
    catalog = load_catalog_set(
        definitions_dir=ROOT / "app" / "modules" / "catalog" / "definitions",
        provider=kinds.provider,
        generated_dir=ROOT / "catalog" / kinds.provider / kinds.version,
        roles={spec.type_key: spec.role for spec in kinds.kinds},
        source_version=kinds.version,
    )
    return {name: kind.ui_hints for name, kind in assemble_all(catalog).items()}


HINTS = _catalog()


class CatalogBackends(FakeBackends):
    """The fake world, with the real catalog's placement knowledge."""

    async def get_kind(self, type_key: str) -> JsonDict | None:
        hints = HINTS.get(type_key)
        if hints is None:
            return None
        return {"typeKey": type_key, "displayName": hints["displayName"], "network": hints["network"]}


def _world() -> CatalogBackends:
    return CatalogBackends(
        components=[
            component("main", "aws_vpc", cidr_block="10.0.0.0/16"),
            component(
                "app-a",
                "aws_subnet",
                parent="main",
                cidr_block="10.0.10.0/24",
                availability_zone="eu-west-1a",
            ),
            component(
                "app-b",
                "aws_subnet",
                parent="main",
                cidr_block="10.0.11.0/24",
                availability_zone="eu-west-1b",
            ),
        ]
    )


def _runtime() -> LangGraphRuntime:
    # No model: the router falls back to keywords and the IaC recipe book designs (deterministic).
    return LangGraphRuntime(ScriptedRouter(configured=False), checkpointer=InMemorySaver())


async def _ask(runtime: LangGraphRuntime, rig: Any, text: str, resume: JsonDict | None = None) -> Any:
    return await runtime.run(
        AgentRequest(agent="planner", text=text, architecture="a", run_id="run-1", resume=resume),
        rig.tools,
        rig.emit,
    )


def _ops(world: CatalogBackends) -> list[JsonDict]:
    return list(world.proposals[-1]["ops"]) if world.proposals else []


def _added(world: CatalogBackends) -> dict[str, JsonDict]:
    return {op["component"]["handle"]: op["component"] for op in _ops(world) if op["op"] == "component.add"}


@pytest.mark.asyncio
async def test_an_ec2_request_asks_public_or_private_then_how_to_connect() -> None:
    world, runtime = _world(), _runtime()
    rig = harness(world)
    text = "add an ec2 instance for the reports"

    first = await _ask(runtime, rig, text)
    ask = first.interrupt
    assert ask is not None and ask["stage"] == "placement" and world.proposals == []
    (tier,) = ask["questions"]
    assert tier["id"] == "aws_instance:tier"
    assert tier["recommended"] == "private"
    assert [option["id"] for option in tier["options"]] == ["private", "public"]
    assert "Only resources inside the VPC can reach it" in tier["options"][0]["hint"]  # the effect

    second = await _ask(runtime, rig, text, {"answers": {"aws_instance:tier": ["private"]}})
    (access,) = second.interrupt["questions"]
    assert access["id"] == "aws_instance:access"
    assert access["prompt"].startswith("A private instance can't be reached from outside the VPC")
    assert access["recommended"] == "ssm"
    assert [o["id"] for o in access["options"]] == ["ssm", "eic", "bastion", "none"]

    done = await _ask(runtime, rig, text, {"answers": {"aws_instance:access": ["eic"]}})
    assert done.interrupt is None and done.proposal_id is not None
    assert done.report["placementChoices"] == {"aws_instance": {"tier": "private", "access": "eic"}}
    added = _added(world)
    server = next(c for c in added.values() if c["kind"] == "aws_instance")
    assert server["overrides"]["associate_public_ip_address"] is False
    endpoint = next(c for c in added.values() if c["kind"] == "aws_ec2_instance_connect_endpoint")
    assert endpoint["parentId"] == server["parentId"]  # in the instance's private subnet
    ssh = next(
        c
        for c in added.values()
        if c["kind"] == "aws_security_group_rule" and c["overrides"].get("from_port") == 22
    )
    assert "cidr_blocks" not in ssh["overrides"] and ssh["overrides"]["source_security_group_id"].endswith(
        "-sg"
    )
    placed = next(item for item in done.report["placement"] if item["kind"] == "aws_instance")
    assert placed["tier"] == "private" and placed["choice"] == {"tier": "private", "access": "eic"}
    assert "Placement:" in done.reply


@pytest.mark.asyncio
async def test_choosing_public_asks_what_may_come_in_instead() -> None:
    world, runtime = _world(), _runtime()
    rig = harness(world)
    text = "add an ec2 web server"
    await _ask(runtime, rig, text)
    second = await _ask(runtime, rig, text, {"answers": {"aws_instance:tier": ["public"]}})
    (inbound,) = second.interrupt["questions"]
    assert inbound["id"] == "aws_instance:inbound" and inbound["recommended"] == "web"
    done = await _ask(runtime, rig, text, {"answers": {"aws_instance:inbound": ["web"]}})
    added = _added(world)
    subnet = next(c for c in added.values() if c["kind"] == "aws_subnet")  # the VPC had no public subnet
    assert subnet["overrides"]["map_public_ip_on_launch"] is True
    assert {c["kind"] for c in added.values()} >= {
        "aws_internet_gateway",
        "aws_route_table",
        "aws_route",
        "aws_route_table_association",
    }
    ports = sorted(
        c["overrides"]["from_port"]
        for c in added.values()
        if c["kind"] == "aws_security_group_rule" and c["overrides"].get("type") == "ingress"
    )
    assert ports == [80, 443]
    assert done.report["placementChoices"]["aws_instance"] == {"tier": "public", "inbound": "web"}


@pytest.mark.asyncio
async def test_a_database_request_asks_who_may_connect() -> None:
    world, runtime = _world(), _runtime()
    rig = harness(world)
    first = await _ask(runtime, rig, "add a postgres database")
    (tier,) = first.interrupt["questions"]
    assert tier["id"] == "aws_db_instance:tier" and tier["recommended"] == "private"
    second = await _ask(
        runtime, rig, "add a postgres database", {"answers": {"aws_db_instance:tier": ["private"]}}
    )
    (access,) = second.interrupt["questions"]
    assert access["recommended"] == "app-only"
    assert "security-group reference" in access["options"][0]["hint"]


@pytest.mark.asyncio
async def test_a_run_that_cannot_pause_takes_the_recommendations_and_says_so() -> None:
    world = _world()
    rig = harness(world)
    outcome = await LangGraphRuntime(ScriptedRouter(configured=False)).run(
        AgentRequest(agent="planner", text="add an ec2 instance", architecture="a"), rig.tools, rig.emit
    )
    assert outcome.report["placementChoices"] == {"aws_instance": {"tier": "private", "access": "ssm"}}
    assert "I assumed the recommended placement" in outcome.reply
    kinds = {c["kind"] for c in _added(world).values()}
    assert {"aws_iam_instance_profile", "aws_vpc_endpoint"} <= kinds  # Session Manager, no NAT


def test_only_requests_that_add_networked_resources_are_asked() -> None:
    assert pq.detect("add an ec2 instance and an aurora database") == ["aws_instance", "aws_rds_cluster"]
    assert pq.detect("why is my database slow?") == []
    assert pq.detect("anything", ["aws_lb", "aws_s3_bucket"]) == ["aws_lb"]  # the router's view wins
    # A mention of something that already exists is not a new resource (a live router said both).
    text = "add a postgres database that the reporting instance reads and writes"
    assert pq.detect(text, ["aws_db_instance", "aws_instance"]) == ["aws_db_instance"]
    assert pq.detect("add another ec2 instance next to our existing instance") == ["aws_instance"]


@pytest.mark.asyncio
async def test_placement_options_tells_where_a_kind_lives_and_what_to_ask() -> None:
    rig = harness(_world())
    options = await rig.tools.call("placement_options", kind="aws_instance")
    assert options["scope"] == "subnet"
    assert [q["id"] for q in options["questions"]] == ["tier", "access", "inbound"]
    subnets = options["network"][0]["subnets"]
    assert {s["handle"]: s["tier"] for s in subnets} == {"app-a": "private", "app-b": "private"}


@pytest.mark.asyncio
async def test_placement_survives_a_model_revision() -> None:
    """A compile error sends the draft back to the model; its revision drops what placement added,
    so placement runs again on it (and does not duplicate anything)."""

    world = _world()
    rig = harness(world)
    ctx = SkillContext(
        request=AgentRequest(agent="iac", text="x", architecture="a"), tools=rig.tools, emit=rig.emit
    )
    ctx.report["placementChoices"] = {"aws_instance": {"tier": "private", "access": "eic"}}
    calls: list[list[str]] = []

    async def revise(errors, current, links):
        calls.append([decl.handle for decl in current])
        return [Decl("ec2", "reports")], []  # fixed the typo, forgot everything placement added

    draft = await iac.build(ctx, [Decl("ec2", "reports"), Decl("ufo", "typo")], [], revise=revise)
    assert "reports-sg" in calls[0]  # the model saw placement's additions…
    kinds = [op["component"]["kind"] for op in draft.ops if op["op"] == "component.add"]
    assert kinds.count("aws_ec2_instance_connect_endpoint") == 1  # …and they are back, once
    assert kinds.count("aws_security_group") == 2  # the instance's and the endpoint's
