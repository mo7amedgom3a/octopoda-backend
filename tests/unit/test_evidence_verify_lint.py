"""Draft verification's generation gate: tflint (style rules) and `terraform test`."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from app.modules.evidence.application.verify import (
    GENERATION_TFLINT_CONFIG,
    TFLINT_CONFIG_FILE,
    DraftVerifier,
)
from app.modules.evidence.ports.inbound import DraftVerifyRequest
from app.modules.evidence.ports.outbound import CommandResult, SandboxResult, ScanPlan
from app.shared.vocabulary import ActorRef, ActorType

FILES = {
    "main.tf": 'module "messaging" {\n  source = "./modules/messaging"\n}\n',
    "modules/messaging/main.tf": 'resource "aws_sqs_queue" "jobs" {}\n',
    "tests/retention.tftest.hcl": 'run "plan" {\n  command = plan\n}\n',
}

TFLINT_ISSUES = {
    "issues": [
        {
            "rule": {"name": "terraform_documented_variables", "severity": "info"},
            "message": "`queue_retention_seconds` variable has no description",
            "range": {"filename": "variables.tf", "start": {"line": 6}},
        }
    ],
    "errors": [],
}

TEST_FAILURE = """tests/retention.tftest.hcl... in progress
  run "uses_the_variable"... fail
tests/retention.tftest.hcl... fail

Error: Test assertion failed

  on tests/retention.tftest.hcl line 15:
The variable does not reach the queue.
"""


class LintingSandbox:
    def __init__(self, *, lint_ok: bool = True, test_ok: bool = True) -> None:
        self.plans: list[ScanPlan] = []
        self.lint_ok = lint_ok
        self.test_ok = test_ok

    async def run(self, plan: ScanPlan) -> SandboxResult:
        self.plans.append(plan)
        results: list[CommandResult] = [
            CommandResult("fmt", 0, "", "", False, 1),
            CommandResult("init", 0, "Initialized", "", False, 1),
            CommandResult("validate", 0, json.dumps({"valid": True, "diagnostics": []}), "", False, 1),
        ]
        ids = {command.id for command in plan.commands}
        if "tflint" in ids:
            stdout = json.dumps({"issues": [], "errors": []} if self.lint_ok else TFLINT_ISSUES)
            results.append(CommandResult("tflint", 0 if self.lint_ok else 2, stdout, "", False, 1))
        if "test" in ids:
            out = "Success! 2 passed, 0 failed." if self.test_ok else TEST_FAILURE
            results.append(CommandResult("test", 0 if self.test_ok else 1, out, "", False, 1))
        return SandboxResult(commands=tuple(results))


def _request(**flags: Any) -> DraftVerifyRequest:
    return DraftVerifyRequest(
        org_id=uuid4(),
        project_id=uuid4(),
        architecture_id=uuid4(),
        requested_by=ActorRef(type=ActorType.AGENT, id="iac"),
        files=dict(FILES),
        **flags,
    )


async def test_lint_and_test_run_in_the_workbench_with_the_generation_config() -> None:
    sandbox = LintingSandbox()
    outcome = await DraftVerifier(sandbox=sandbox, backend="http", plugin_dir=None).verify(
        _request(lint=True, test=True)
    )
    sent = sandbox.plans[0]
    assert sent.image_key == "workbench"  # `test` needs the provider mirror
    assert [command.id for command in sent.commands] == ["fmt", "init", "validate", "tflint", "test"]
    tflint = sent.commands[3].argv
    assert tflint[tflint.index("--config") : tflint.index("--config") + 2] == ("--config", TFLINT_CONFIG_FILE)
    assert "--minimum-failure-severity=notice" in tflint
    # the config sits in every directory tflint --recursive visits
    for folder in ("", "modules/", "modules/messaging/", "tests/"):
        assert sent.files[f"{folder}{TFLINT_CONFIG_FILE}"] == GENERATION_TFLINT_CONFIG
    assert outcome.ok is True
    assert [step["id"] for step in outcome.steps] == ["fmt", "init", "validate", "tflint", "test"]


async def test_a_style_issue_fails_the_gate_with_the_rule_and_line() -> None:
    outcome = await DraftVerifier(
        sandbox=LintingSandbox(lint_ok=False), backend="http", plugin_dir=None
    ).verify(_request(lint=True))
    assert outcome.ok is False
    lint = next(item for item in outcome.diagnostics if item["summary"].startswith("tflint"))
    assert lint["summary"] == "tflint terraform_documented_variables"
    assert (lint["file"], lint["line"]) == ("variables.tf", 6)


async def test_a_failing_test_run_is_reported() -> None:
    outcome = await DraftVerifier(
        sandbox=LintingSandbox(test_ok=False), backend="http", plugin_dir=None
    ).verify(_request(test=True))
    assert outcome.ok is False
    failure = outcome.diagnostics[-1]
    assert failure["summary"] == "terraform test failed"
    assert 'run "uses_the_variable"... fail' in failure["detail"]
    assert "Test assertion failed" in failure["detail"]


async def test_no_lint_config_without_lint() -> None:
    sandbox = LintingSandbox()
    await DraftVerifier(sandbox=sandbox, backend="http", plugin_dir=None).verify(_request())
    assert TFLINT_CONFIG_FILE not in sandbox.plans[0].files
    assert sandbox.plans[0].image_key == "scanner"
