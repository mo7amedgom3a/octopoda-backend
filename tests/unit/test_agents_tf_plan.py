"""A10 Terraform planner: write → check (repair) → sandbox (repair) → save a draft."""

from __future__ import annotations

import asyncio
from typing import Any

from app.modules.agents.adapters.terraform_plan_adapter import parse_spec, validation_report
from app.modules.agents.application.skills import tf_plan
from app.modules.agents.application.skills.base import SkillContext
from app.modules.agents.ports.outbound import AgentRequest, JsonDict
from app.modules.agents.testing.fakes import RecordingEmitter

CONTEXT: JsonDict = {
    "headRevision": 7,
    "components": [
        {"handle": "orders-db", "kind": "aws_db_instance", "literals": {"instance_class": "db.t3.medium"}}
    ],
    "approved": None,
    "specSchema": {"type": "object"},
}
GOOD: JsonDict = {
    "variables": [
        {
            "name": "db_instance_class",
            "type": "string",
            "description": "RDS instance class",
            "default": "db.t3.medium",
            "binds": [{"component": "orders-db", "attr": "instance_class"}],
        }
    ]
}
BAD: JsonDict = {"variables": [{"name": "unused", "type": "string", "description": "x"}]}


class FakeTools:
    def __init__(self, *, sandbox: list[JsonDict] | None = None) -> None:
        self.calls: list[tuple[str, JsonDict]] = []
        self.sandbox = list(sandbox or [])

    async def call(self, name: str, **arguments: Any) -> JsonDict:
        self.calls.append((name, arguments))
        if name == "terraform_plan_context":
            return dict(CONTEXT)
        if name == "check_terraform_spec":
            spec = arguments["spec"]
            unused = [v for v in spec.get("variables") or [] if not v.get("binds")]
            issues = [
                {
                    "severity": "error",
                    "code": "unused_variable",
                    "path": "variables[0]",
                    "message": "no binds",
                }
                for _ in unused
            ]
            return {"headRevision": 7, "ok": not issues, "issues": issues}
        if name == "verify_terraform_spec":
            return self.sandbox.pop(0) if self.sandbox else {"error": {"message": "no sandbox"}}
        if name == "save_terraform_plan":
            return {"planId": "tfp_1", "status": "draft", "baseRevision": arguments["baseRevision"]}
        raise AssertionError(name)

    def saved(self) -> JsonDict:
        return next(args for name, args in self.calls if name == "save_terraform_plan")


def _ctx(tools: FakeTools) -> SkillContext:
    request = AgentRequest(agent="terraform", text="plan it", architecture="orders", run_id=None)
    return SkillContext(request=request, tools=tools, emit=RecordingEmitter())


def _designer(*answers: JsonDict) -> tuple[tf_plan.Design, list[JsonDict | None]]:
    queue = list(answers)
    feedback: list[JsonDict | None] = []

    async def design(
        context: JsonDict, fb: JsonDict | None, previous: JsonDict | None
    ) -> tuple[JsonDict, str] | None:
        feedback.append(fb)
        return (queue.pop(0), "summary") if queue else None

    return design, feedback


def test_without_a_model_the_baseline_plan_is_saved() -> None:
    tools = FakeTools()
    ctx = _ctx(tools)
    report = asyncio.run(tf_plan.plan(ctx))
    saved = tools.saved()
    assert saved["spec"]["locals"]["common_tags"] == {"Project": "orders", "ManagedBy": "Terraform"}
    assert "aws_db_instance" in saved["spec"]["readme"]
    assert saved["baseRevision"] == 7
    assert report["planId"] == "tfp_1"
    assert parse_spec(saved["spec"]).locals.common_tags  # type: ignore[union-attr]
    assert "Terraform plan drafted" in "".join(ctx.reply)


def test_a_spec_with_errors_is_repaired_with_the_issues() -> None:
    tools = FakeTools()
    design, feedback = _designer(BAD, GOOD)
    report = asyncio.run(tf_plan.plan(_ctx(tools), design=design))
    assert tools.saved()["spec"] == GOOD
    assert feedback[0] is None
    assert feedback[1] is not None and feedback[1]["issues"][0]["code"] == "unused_variable"
    assert report["variables"] == 1


def test_an_unrepairable_spec_falls_back_to_the_baseline() -> None:
    tools = FakeTools()
    design, _ = _designer(BAD, BAD, BAD)
    report = asyncio.run(tf_plan.plan(_ctx(tools), design=design))
    assert tools.saved()["spec"].get("variables") is None
    assert report["discarded"]


def test_a_sandbox_failure_goes_back_to_the_designer() -> None:
    failed = {
        "ok": False,
        "steps": [{"id": "fmt", "ok": True}, {"id": "tflint", "ok": False, "exitCode": 2}],
        "diagnostics": [{"severity": "error", "summary": "tflint terraform_documented_variables"}],
        "validation": {"passed": False, "steps": []},
    }
    passed = {
        "ok": True,
        "steps": [{"id": "fmt", "ok": True}, {"id": "tflint", "ok": True}],
        "diagnostics": [],
        "validation": {"passed": True, "steps": [{"name": "tflint", "ok": True}]},
    }
    tools = FakeTools(sandbox=[failed, passed])
    design, feedback = _designer(GOOD, GOOD)
    report = asyncio.run(tf_plan.plan(_ctx(tools), design=design, sandbox=True))
    assert feedback[1] is not None and "tflint" in feedback[1]["sandbox"][0]["summary"]
    assert tools.saved()["validation"] == {
        "passed": True,
        "steps": [{"name": "tflint", "ok": True}],
        "repairs": 1,
    }
    assert report["sandbox"]["ok"] is True


def test_an_unavailable_sandbox_is_reported_not_fatal() -> None:
    tools = FakeTools()
    report = asyncio.run(tf_plan.plan(_ctx(tools), sandbox=True))
    assert report["sandbox"] == {"ok": None, "skipped": "no sandbox"}
    assert tools.saved()["validation"] is None


def test_structural_errors_become_issues_and_reports_map_steps() -> None:
    issues = parse_spec({"variables": [{"name": "Bad-Name", "description": "x"}], "nope": 1})
    assert isinstance(issues, list)
    assert {item["code"] for item in issues} == {"invalid_spec"}
    assert any(item["path"].startswith("variables[0]") for item in issues)
    report = validation_report(
        {
            "ok": False,
            "steps": [
                {"id": "fmt", "ok": True},
                {"id": "validate", "ok": False, "exitCode": 1},
                {"id": "test", "ok": False, "exitCode": 1},
            ],
            "diagnostics": [
                {"severity": "error", "summary": "Missing required argument"},
                {"severity": "error", "summary": "terraform test failed"},
            ],
        },
        bundle_hash="abc",
    )
    assert [step.name for step in report.steps] == ["fmt", "validate", "test"]
    assert report.steps[1].diagnostics == [{"severity": "error", "summary": "Missing required argument"}]
    assert report.steps[2].diagnostics == [{"severity": "error", "summary": "terraform test failed"}]
    assert not report.passed and report.bundle_hash == "abc"
