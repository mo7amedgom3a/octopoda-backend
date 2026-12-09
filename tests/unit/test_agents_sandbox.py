"""Draft verification: the evidence verifier's parsing (fmt/init/validate/plan), the agents' sandbox
tools and quota, and the LangGraph sandbox step that tests every draft before it is proposed (and
repairs it), plus the head sync at finalize."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest

from app.core.ids import IdPrefix, encode
from app.modules.agents.application.skills.base import Draft, SkillContext
from app.modules.agents.graph.nodes import sync_with_head
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.ports.outbound import AgentRequest
from app.modules.agents.testing import harness
from app.modules.agents.testing.fake_llm import ScriptedRouter
from app.modules.agents.testing.fakes import FakeBackends, component
from app.modules.evidence.application.verify import DraftVerifier, plan_inputs
from app.modules.evidence.ports.inbound import DraftVerifyRequest
from app.modules.evidence.ports.outbound import CommandResult, SandboxResult, ScanPlan
from app.shared.vocabulary import ActorRef, ActorType

BUCKET = uuid4()


class ScriptedSandbox:
    def __init__(self, *, validate_ok: bool = True, findings: list[dict[str, object]] | None = None) -> None:
        self.plans: list[ScanPlan] = []
        self.validate_ok = validate_ok
        self.findings = findings or []

    async def run(self, plan: ScanPlan) -> SandboxResult:
        self.plans.append(plan)
        validate = {
            "valid": self.validate_ok,
            "diagnostics": []
            if self.validate_ok
            else [
                {
                    "severity": "error",
                    "summary": "Unsupported argument",
                    "detail": 'An argument named "bogus" is not expected here.',
                    "range": {"filename": "main.tf", "start": {"line": 3}},
                }
            ],
        }
        commands = [
            CommandResult("fmt", 0, "", "", False, 1),
            CommandResult("init", 0, "Initialized", "", False, 1),
            CommandResult("validate", 0 if self.validate_ok else 1, json.dumps(validate), "", False, 1),
        ]
        if any(command.id == "checkov" for command in plan.commands):
            commands += [
                CommandResult("checkov", 1, "", "", False, 1),
                CommandResult(
                    "checkov_filter",
                    0,
                    json.dumps({"results": {"failed_checks": self.findings}}),
                    "",
                    False,
                    1,
                ),
            ]
        return SandboxResult(commands=tuple(commands))


class PlanningSandbox(ScriptedSandbox):
    """A sandbox with providers: fmt/init/validate pass, then plan + its summary."""

    def __init__(self, *, plan_ok: bool = True, providers: bool = True) -> None:
        super().__init__()
        self.plan_ok = plan_ok
        self.providers = providers

    async def run(self, plan: ScanPlan) -> SandboxResult:
        self.plans.append(plan)
        if not self.providers:
            missing = "Error: Failed to install provider hashicorp/aws"
            return SandboxResult(
                commands=(
                    CommandResult("fmt", 0, "", "", False, 1),
                    CommandResult("init", 1, "", missing, False, 1),
                    CommandResult("validate", 1, "", missing, False, 1),
                    CommandResult("plan_override", 0, "", "", False, 1),
                    CommandResult("plan", 1, "", "Error: Required plugins are not installed", False, 1),
                    CommandResult("plan_summary", 1, "", "", False, 1),
                )
            )
        summary = {
            "add": 1,
            "change": 0,
            "destroy": 0,
            "replace": 0,
            "resources": ["module.storage.aws_s3_bucket.invoices"],
        }
        return SandboxResult(
            commands=(
                CommandResult("fmt", 0, "", "", False, 1),
                CommandResult("init", 0, "Initialized", "", False, 1),
                CommandResult("validate", 0, json.dumps({"valid": True, "diagnostics": []}), "", False, 1),
                CommandResult("plan_override", 0, "", "", False, 1),
                CommandResult(
                    "plan",
                    0 if self.plan_ok else 1,
                    "",
                    "" if self.plan_ok else 'banner\nError: No value for required variable "region"\n',
                    False,
                    1,
                ),
                CommandResult("plan_summary", 0, json.dumps(summary) if self.plan_ok else "", "", False, 1),
            )
        )


def _planned(addresses: dict[str, str]) -> DraftVerifyRequest:
    return replace(_request(scan=False), plan=True, addresses=addresses)


@pytest.mark.asyncio
async def test_verifier_plans_in_the_workbench_and_reports_what_it_would_create() -> None:
    sandbox = PlanningSandbox()
    outcome = await DraftVerifier(sandbox=sandbox, backend="http", plugin_dir=None).verify(
        _planned(
            {
                "module.storage.aws_s3_bucket.invoices": str(BUCKET),
                "module.storage.aws_s3_bucket.logs": str(uuid4()),
            }
        )
    )
    sent = sandbox.plans[0]
    assert sent.image_key == "workbench"  # the image with the offline provider mirror
    ids = [command.id for command in sent.commands]
    assert ids == ["fmt", "init", "validate", "plan_override", "plan", "plan_summary"]
    assert "-refresh=false" in sent.commands[4].argv
    assert outcome.ok is True
    assert [step["id"] for step in outcome.steps] == ["fmt", "init", "validate", "plan"]
    assert outcome.plan is not None
    assert outcome.plan["add"] == 1
    assert outcome.plan["missing"] == ["module.storage.aws_s3_bucket.logs"]


@pytest.mark.asyncio
async def test_verifier_fails_a_draft_whose_plan_fails() -> None:
    outcome = await DraftVerifier(
        sandbox=PlanningSandbox(plan_ok=False), backend="http", plugin_dir=None
    ).verify(_planned({}))
    assert outcome.ok is False
    assert outcome.diagnostics[-1]["summary"] == "plan failed"
    assert outcome.diagnostics[-1]["detail"].startswith("Error: No value for required variable")


@pytest.mark.asyncio
async def test_verifier_skips_the_plan_where_there_are_no_providers() -> None:
    outcome = await DraftVerifier(
        sandbox=PlanningSandbox(providers=False), backend="http", plugin_dir=None
    ).verify(_planned({}))
    assert outcome.ok is True
    assert outcome.plan == {"skipped": "the sandbox has no Terraform provider mirror"}
    assert {step["id"] for step in outcome.steps if step.get("skipped")} == {"init", "validate", "plan"}


@pytest.mark.asyncio
async def test_unplanned_checks_keep_the_scanner_image() -> None:
    sandbox = ScriptedSandbox()
    await DraftVerifier(sandbox=sandbox, backend="http", plugin_dir=None).verify(_request(scan=False))
    assert sandbox.plans[0].image_key == "scanner"
    assert "plan" not in [command.id for command in sandbox.plans[0].commands]


@pytest.mark.asyncio
async def test_finalize_notes_a_head_that_moved_under_the_run() -> None:
    world = FakeBackends(components=[component("main", "aws_vpc")], revision=7)
    rig = harness(world)
    ctx = SkillContext(
        request=AgentRequest(agent="iac", text="x", architecture="a"), tools=rig.tools, emit=rig.emit
    )
    ctx._graph = {"revision": 5, "components": []}  # what the run read when it started
    await sync_with_head(ctx, [Draft("iac", base_revision=5)], agent="iac")
    assert ctx.report["sync"] == {"state": "moved", "fromRevision": 5, "toRevision": 7}
    assert ("iac", "sync") in rig.emit.nodes


def _request(*, scan: bool) -> DraftVerifyRequest:
    return DraftVerifyRequest(
        org_id=uuid4(),
        project_id=uuid4(),
        architecture_id=uuid4(),
        requested_by=ActorRef(type=ActorType.AGENT, id="octopoda-iac"),
        files={"main.tf": 'resource "aws_s3_bucket" "invoices" {}\n'},
        addresses={"aws_s3_bucket.invoices": str(BUCKET)},
        scan=scan,
    )


@pytest.mark.asyncio
async def test_verifier_runs_fmt_init_validate_and_stores_nothing() -> None:
    sandbox = ScriptedSandbox()
    outcome = await DraftVerifier(sandbox=sandbox, backend="http", plugin_dir="/plugins").verify(
        _request(scan=False)
    )
    assert outcome.ok is True
    argv = [command.argv for command in sandbox.plans[0].commands]
    assert argv[1] == ("tofu", "init", "-backend=false", "-input=false", "-no-color", "-plugin-dir=/plugins")
    assert [step["id"] for step in outcome.steps] == ["fmt", "init", "validate"]


@pytest.mark.asyncio
async def test_verifier_reports_validate_diagnostics() -> None:
    outcome = await DraftVerifier(
        sandbox=ScriptedSandbox(validate_ok=False), backend="http", plugin_dir=None
    ).verify(_request(scan=False))
    assert outcome.ok is False
    assert outcome.diagnostics[0] == {
        "severity": "error",
        "summary": "Unsupported argument",
        "detail": 'An argument named "bogus" is not expected here.',
        "file": "main.tf",
        "line": 3,
    }


@pytest.mark.asyncio
async def test_verifier_pins_checkov_findings_and_blocks_on_high() -> None:
    finding = {
        "check_id": "CKV_AWS_145",
        "check_name": "Ensure the bucket is KMS encrypted",
        "severity": "HIGH",
        "resource": "aws_s3_bucket.invoices",
        "file_path": "/main.tf",
        "file_line_range": [1, 1],
    }
    outcome = await DraftVerifier(
        sandbox=ScriptedSandbox(findings=[finding]), backend="http", plugin_dir=None
    ).verify(_request(scan=True))
    assert outcome.ok is False  # a high finding blocks
    assert outcome.findings[0]["ruleId"] == "CKV_AWS_145"
    assert outcome.findings[0]["componentId"] == str(BUCKET)


@pytest.mark.asyncio
async def test_verifier_refuses_unsafe_paths() -> None:
    request = _request(scan=False)
    bad = replace(request, files={"../etc/passwd": "x"})
    outcome = await DraftVerifier(sandbox=ScriptedSandbox(), backend="http", plugin_dir=None).verify(bad)
    assert outcome.ok is False and outcome.error is not None


class ProviderlessSandbox:
    """The scan image has no provider cache: init/validate cannot run, fmt and scanners can."""

    async def run(self, plan: ScanPlan) -> SandboxResult:
        return SandboxResult(
            commands=(
                CommandResult("fmt", 0, "", "", False, 1),
                CommandResult(
                    "init",
                    1,
                    "",
                    "Error: Missing required provider\nThis configuration requires provider "
                    "registry.opentofu.org/hashicorp/aws.",
                    False,
                    1,
                ),
                CommandResult("validate", 1, "", "Error: Missing required provider", False, 1),
            )
        )


@pytest.mark.asyncio
async def test_verifier_reports_a_providerless_sandbox_as_skipped_not_failed() -> None:
    outcome = await DraftVerifier(sandbox=ProviderlessSandbox(), backend="http", plugin_dir=None).verify(
        _request(scan=False)
    )
    assert outcome.ok is True
    skipped = {step["id"] for step in outcome.steps if step.get("skipped")}
    assert skipped == {"init", "validate"}
    assert outcome.diagnostics[0]["summary"] == "validate skipped"


@pytest.mark.asyncio
async def test_sandbox_tools_have_a_per_run_quota() -> None:
    rig = harness(FakeBackends(components=[component("main", "aws_vpc")]))
    rendered = await rig.tools.call("render_terraform")
    assert 'resource "aws_vpc" "main"' in rendered["content"]["main.tf"]
    for _ in range(5):
        assert (await rig.tools.call("sandbox_validate"))["ok"] is True
    assert (await rig.tools.call("sandbox_scan"))["ok"] is True
    third = await rig.tools.call("sandbox_validate")
    assert third["error"]["code"] == "OCTO_AGENT_429_SANDBOX_QUOTA"
    assert (await rig.tools.call("sandbox_validate", proposalId="nope"))["error"]["code"] == (
        "OCTO_AGENT_422_TOOL_ARGUMENTS"
    )


@pytest.mark.asyncio
async def test_verifier_uses_the_callers_run_id_and_returns_the_session_log() -> None:
    sandbox = ScriptedSandbox()
    run_id = uuid4()
    outcome = await DraftVerifier(sandbox=sandbox, backend="http", plugin_dir=None).verify(
        replace(_request(scan=True), run_id=run_id)
    )
    assert sandbox.plans[0].run_id == str(run_id)
    assert sandbox.plans[0].workspace_id == encode(IdPrefix.WORKSPACE, run_id)
    assert "$ tofu fmt -check -recursive -list=true" in outcome.log
    assert "[exit 0" in outcome.log
    assert "parsed into the check's result" in outcome.log  # tool JSON is summarised, not copied
    assert "sanitized artifact" not in outcome.log  # a draft stores nothing


@pytest.mark.asyncio
async def test_a_sandbox_check_streams_progress_and_keeps_its_log_out_of_the_model() -> None:
    fake = FakeBackends(components=[component("main", "aws_vpc")])
    fake.verify_result = {**fake.verify_result, "logTail": "$ tofu validate\nSuccess!\n"}
    rig = harness(fake)

    result = await rig.tools.call("sandbox_validate")

    assert "logTail" not in result  # the model sees steps and findings, not the session
    kinds = [kind for kind, _, _ in rig.emit.events]
    assert kinds == ["tool_call", "tool_progress", "tool_result"]
    call_id = rig.emit.events[0][1]
    assert all(event[1] == call_id for event in rig.emit.events)
    assert rig.emit.events[1][2] == {
        "workspaceId": encode(IdPrefix.WORKSPACE, call_id),
        "phase": "sandbox_started",
    }
    assert fake.verifications[-1]["runId"] == call_id  # the sandbox is named after the call
    assert rig.emit.tool_calls[-1]["result"]["logTail"] == "$ tofu validate\nSuccess!\n"


@pytest.mark.asyncio
async def test_other_tools_do_not_report_sandbox_progress() -> None:
    rig = harness(FakeBackends(components=[component("main", "aws_vpc")]))
    await rig.tools.call("render_terraform")
    assert [kind for kind, _, _ in rig.emit.events] == ["tool_call", "tool_result"]


_FAILED = {
    "ok": False,
    "steps": [{"id": "fmt", "ok": True}, {"id": "validate", "ok": False}, {"id": "plan", "ok": False}],
    "diagnostics": [
        {
            "severity": "error",
            "summary": "Unsupported argument",
            "file": "modules/messaging/main.tf",
            "line": 4,
        }
    ],
    "findings": [],
    "plan": {"ok": False},
}
_PASSED = {
    "ok": True,
    "steps": [{"id": step, "ok": True} for step in ("fmt", "init", "validate", "plan")],
    "diagnostics": [],
    "findings": [],
    "plan": {"ok": True, "add": 3, "change": 0, "destroy": 0, "replace": 0, "missing": []},
}


def _sandbox_world() -> FakeBackends:
    return FakeBackends(
        components=[component("main", "aws_vpc"), component("a", "aws_subnet", parent="main")]
    )


async def _design(world: FakeBackends, router: ScriptedRouter | None = None) -> Any:
    rig = harness(world)
    outcome = await LangGraphRuntime(router or ScriptedRouter(), sandbox_verify=True).run(
        AgentRequest(agent="iac", text="Add an SQS queue for payments", architecture="a"), rig.tools, rig.emit
    )
    return outcome, rig


@pytest.mark.asyncio
async def test_a_draft_is_tested_in_the_sandbox_before_it_is_proposed() -> None:
    world = _sandbox_world()
    world.verify_result = _PASSED
    outcome, rig = await _design(world)

    assert len(world.verifications) == 1
    tested = world.verifications[0]
    assert (
        tested["proposalId"] is None and tested["ops"] and tested["plan"] is True
    )  # the draft, not a proposal
    assert outcome.proposal_id is not None
    assert outcome.report["verify"]["ok"] is True
    assert outcome.report["verify"]["plan"]["add"] == 3
    assert "Tested in the sandbox" in outcome.reply
    nodes = [name for _agent, name in rig.emit.nodes]
    assert nodes.index("sandbox") < nodes.index("finalize")


@pytest.mark.asyncio
async def test_a_failing_draft_goes_back_to_the_designer_with_the_diagnostics() -> None:
    world = _sandbox_world()
    world.verify_results = [_FAILED, _PASSED]
    router = ScriptedRouter()
    outcome, _ = await _design(world, router)

    assert len(world.verifications) == 2
    assert outcome.report["verify"]["ok"] is True
    assert outcome.report["verify"]["attempt"] == 2
    assert "sandboxFeedback" not in outcome.report
    designs = [
        str(messages[-1].content)
        for messages in router.seen
        if "sandbox_diagnostics" in str(messages[-1].content)
    ]
    assert designs and "Unsupported argument" in designs[0]
    assert outcome.proposal_id is not None


@pytest.mark.asyncio
async def test_a_draft_that_keeps_failing_is_proposed_with_the_failure_on_the_review() -> None:
    world = _sandbox_world()
    world.verify_result = _FAILED
    outcome, _ = await _design(world)

    assert len(world.verifications) == 3  # the design and two repairs
    assert outcome.report["verify"]["ok"] is False
    assert outcome.report["verify"]["diagnostics"] == [
        "error: Unsupported argument (modules/messaging/main.tf:4)"
    ]
    assert "did not pass the sandbox test" in " ".join(outcome.report["review"]["reasons"])


@pytest.mark.asyncio
async def test_an_unavailable_sandbox_is_reported_not_retried() -> None:
    world = _sandbox_world()
    world.verify_result = {"error": {"code": "OCTO_AGENT_503_SANDBOX", "message": "The sandbox is down"}}
    outcome, _ = await _design(world)

    assert len(world.verifications) == 1
    assert outcome.report["verify"] == {"ok": None, "skipped": "The sandbox is down"}
    assert outcome.proposal_id is not None


@pytest.mark.asyncio
async def test_a_proposal_overlapping_edits_made_meanwhile_is_redesigned_on_the_new_head() -> None:
    world = _sandbox_world()
    world.verify_result = _PASSED
    world.propose_errors = [
        {
            "code": "OCTO_WH_409_STALE_REVISION",
            "message": "baseRevision 1 is stale (head is 2)",
            "details": {"currentRevision": 2, "paths": ["/overrides/cidr_block"]},
        }
    ]
    outcome, _ = await _design(world)

    assert outcome.proposal_id is not None  # the second design landed
    assert outcome.report["sync"]["state"] == "redesigned"
    assert outcome.report["sync"]["paths"] == ["/overrides/cidr_block"]
    assert len(world.verifications) == 2  # the redesign was tested too
    assert "changed while I was working" in outcome.reply


def test_plan_inputs_fill_only_the_root_variables_without_a_default() -> None:
    files = {
        "variables.tf": (
            'variable "region" {\n  description = "AWS region"\n  type        = string\n}\n\n'
            'variable "db_orders_password" {\n  type      = string\n  sensitive = true\n}\n\n'
            'variable "replicas" {\n  type = number\n}\n\n'
            'variable "tags" {\n  type    = map(string)\n  default = {}\n}\n'
        ),
        "modules/data/variables.tf": 'variable "subnet_id" {\n  type = string\n}\n',
    }
    assert plan_inputs(files) == {
        "region": "us-east-1",
        "db_orders_password": "octopoda-plan-placeholder",
        "replicas": 1,
    }


@pytest.mark.asyncio
async def test_a_planned_draft_carries_its_placeholder_inputs() -> None:
    sandbox = PlanningSandbox()
    request = replace(
        _planned({}), files={"variables.tf": 'variable "region" {\n  type = string\n}\n', "main.tf": ""}
    )
    await DraftVerifier(sandbox=sandbox, backend="http", plugin_dir=None).verify(request)
    assert json.loads(sandbox.plans[0].files["zz_octopoda_plan.auto.tfvars.json"]) == {"region": "us-east-1"}
