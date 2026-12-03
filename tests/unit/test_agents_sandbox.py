"""Draft verification: the evidence verifier's parsing, the agents' sandbox tools and quota, and the
LangGraph finalize step that verifies a proposal."""

from __future__ import annotations

import json
from dataclasses import replace
from uuid import uuid4

import pytest

from app.core.ids import IdPrefix, encode
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.ports.outbound import AgentRequest
from app.modules.agents.testing import harness
from app.modules.agents.testing.fake_llm import ScriptedRouter
from app.modules.agents.testing.fakes import FakeBackends, component
from app.modules.evidence.application.verify import DraftVerifier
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


@pytest.mark.asyncio
async def test_finalize_verifies_the_proposal_when_enabled() -> None:
    world = FakeBackends(
        components=[component("main", "aws_vpc"), component("a", "aws_subnet", parent="main")]
    )
    world.verify_result = {
        "ok": False,
        "steps": [{"id": "validate", "ok": False}],
        "diagnostics": [{"severity": "error", "summary": "Unsupported argument"}],
        "findings": [],
    }
    rig = harness(world)
    outcome = await LangGraphRuntime(ScriptedRouter(), sandbox_verify=True).run(
        AgentRequest(agent="iac", text="Add an SQS queue for payments", architecture="a"), rig.tools, rig.emit
    )
    assert [{k: v for k, v in item.items() if k != "runId"} for item in world.verifications] == [
        {"proposalId": outcome.proposal_id, "scan": False}
    ]
    assert outcome.report["verify"]["ok"] is False
    assert outcome.report["verify"]["diagnostics"] == ["error: Unsupported argument"]
    assert "did not validate in the sandbox" in " ".join(outcome.report["review"]["reasons"])
