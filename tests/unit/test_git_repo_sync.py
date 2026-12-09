"""Repo sync pieces: mock source, report/diff/verdict/comment, source-scan helpers, local plan."""

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from app.modules.evidence.application.source_scan import (
    OVERRIDE_FILE,
    SourceScanError,
    _plan_counts,
    _read_plan,
    check_files,
    plan_commands,
)
from app.modules.evidence.infrastructure.sandbox.local import LocalSandbox
from app.modules.evidence.ports.outbound import CommandResult, ScanPlan
from app.modules.git_integration.domain.report import MARKER, component_diff, render_comment, verdict
from app.modules.git_integration.infrastructure.mock_source import MockRepoSource, RepoNotFoundError
from app.modules.git_integration.ports.outbound import GraphNode

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
PLAN = json.loads((EXAMPLES / "orders-infra" / "plan.json").read_text())


# --- mock source -----------------------------------------------------------------------------


async def test_mock_source_serves_only_terraform_files_with_a_content_sha(tmp_path: Path) -> None:
    repo = tmp_path / "infra"
    (repo / "modules" / "net").mkdir(parents=True)
    (repo / ".terraform").mkdir()
    (repo / "main.tf").write_text('resource "aws_s3_bucket" "b" {}\n')
    (repo / "prod.tfvars").write_text('region = "us-east-1"\n')
    (repo / "modules" / "net" / "vpc.tf").write_text('resource "aws_vpc" "v" {}\n')
    (repo / "README.md").write_text("# no\n")
    (repo / ".terraform" / "cached.tf").write_text("# provider cache\n")
    source = MockRepoSource(tmp_path)

    assert await source.repositories() == ["octopoda-examples/infra"]
    snapshot = await source.fetch("octopoda-examples/infra", branch="main", root_path=".")
    # The scanners and the importer read the Terraform inputs under the plan root ...
    assert sorted(snapshot.terraform_files) == ["main.tf", "modules/net/vpc.tf", "prod.tfvars"]
    # ... while the sandbox/agent view is the repo-wide text tree (local modules resolve).
    assert sorted(snapshot.files) == [
        "README.md",
        "main.tf",
        "modules/net/vpc.tf",
        "prod.tfvars",
    ]
    assert ".terraform/cached.tf" not in snapshot.tree
    again = await source.fetch("octopoda-examples/infra", branch="main", root_path=".")
    assert snapshot.commit_sha == again.commit_sha and len(snapshot.commit_sha) == 40
    (repo / "main.tf").write_text('resource "aws_s3_bucket" "c" {}\n')
    assert (
        await source.fetch("octopoda-examples/infra", branch="main", root_path=".")
    ).commit_sha != snapshot.commit_sha

    sub = await source.fetch("octopoda-examples/infra", branch="main", root_path="modules/net")
    assert list(sub.terraform_files) == ["vpc.tf"]


@pytest.mark.parametrize(
    ("name", "root"),
    [
        ("someone/infra", "."),
        ("octopoda-examples/../etc", "."),
        ("octopoda-examples/infra", "../.."),
        ("octopoda-examples/missing", "."),
    ],
)
async def test_mock_source_refuses_unknown_or_escaping_paths(tmp_path: Path, name: str, root: str) -> None:
    (tmp_path / "infra").mkdir()
    (tmp_path / "infra" / "main.tf").write_text("")
    with pytest.raises(RepoNotFoundError):
        await MockRepoSource(tmp_path).fetch(name, branch="main", root_path=root)


async def test_the_orders_fixture_is_a_mock_repository() -> None:
    assert "octopoda-examples/orders-infra" in await MockRepoSource().repositories()


# --- report ----------------------------------------------------------------------------------


def node(handle: str, kind: str = "aws_s3_bucket", **overrides: Any) -> GraphNode:
    return GraphNode(id=handle, handle=handle, kind=kind, overrides=overrides)


def test_component_diff_by_handle() -> None:
    head = [node("a"), node("b", versioning=True), node("c")]
    proposed = [node("a"), node("b", versioning=False), node("d")]
    assert component_diff(head, proposed) == {"added": ["d"], "changed": ["b"], "removed": ["c"]}


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        ({"status": "failed"}, "fail"),
        ({"status": "succeeded", "findings": {"status": "passed", "summary": {"high": 1}}}, "warn"),
        (
            {
                "status": "succeeded",
                "findings": {"status": "passed", "summary": {}},
                "import": {"unmapped": ["x"]},
            },
            "warn",
        ),
        ({"status": "succeeded", "findings": {"status": "failed", "summary": {}}}, "warn"),
        (
            {
                "status": "succeeded",
                "findings": {"status": "passed", "summary": {"low": 3}},
                "import": {"unmapped": []},
            },
            "pass",
        ),
    ],
)
def test_verdict(report: dict[str, Any], expected: str) -> None:
    assert verdict(report) == expected


def test_comment_rendering() -> None:
    report = {
        "status": "succeeded",
        "verdict": "warn",
        "repository": {"fullName": "octopoda-examples/orders-infra", "branch": "main", "commitSha": "a" * 40},
        "plan": {"summary": {"add": 25, "change": 0, "destroy": 0}},
        "import": {
            "coverage": {"supported": 23, "total": 25},
            "unmapped": ["aws_lambda_permission"],
            "proposalId": "prp_1",
        },
        "diff": {"added": [f"h{i}" for i in range(10)], "changed": [], "removed": []},
        "cost": {"currentCents": 0, "proposedCents": 20902, "deltaCents": 20902},
        "findings": {
            "summary": {"high": 1, "total": 1},
            "top": [
                {
                    "severity": "high",
                    "ruleId": "CKV_AWS_145",
                    "title": "Ensure S3 bucket is encrypted",
                    "file": "storage.tf",
                    "line": 4,
                }
            ],
        },
    }
    markdown = render_comment(report, architecture="orders-infra", links={"Proposal": "/v1/proposals/prp_1"})
    assert markdown.startswith(MARKER)
    assert "⚠️ Octopoda · `orders-infra`" in markdown
    assert "**Plan** +25 ~0 -0" in markdown
    assert "23/25 mapped, 1 generic (aws_lambda_permission) · proposal `prp_1`" in markdown
    assert "| Added | 10 |" in markdown and " …" in markdown  # only 8 handles shown
    assert "$0.00 → $209.02 / month (+$209.02)" in markdown
    assert "| high | `CKV_AWS_145` Ensure S3 bucket is encrypted | storage.tf:4 |" in markdown
    assert "[Proposal](/v1/proposals/prp_1)" in markdown


def test_failed_comment_names_the_step() -> None:
    markdown = render_comment(
        {"status": "failed", "verdict": "fail", "error": {"step": "plan", "message": "Unsupported block"}},
        architecture="a",
    )
    assert "❌" in markdown and "**Sync failed** at `plan`: Unsupported block" in markdown


# --- source scan helpers ---------------------------------------------------------------------


def test_plan_commands_write_the_override_inside_the_sandbox() -> None:
    commands = plan_commands(iac="terraform", plugin_dir="/cache")
    assert [c.id for c in commands] == ["plan_override", "plan_init", "plan_plan", "plan_show"]
    assert OVERRIDE_FILE in " ".join(commands[0].argv)
    assert "-plugin-dir=/cache" in commands[1].argv
    assert "-refresh=false" in commands[2].argv
    assert not any(item.startswith("AWS_") for command in commands for item in command.env)


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({}, "no Terraform files"),
        ({"../x.tf": ""}, "unsafe"),
        ({"/etc/x.tf": ""}, "unsafe"),
        ({OVERRIDE_FILE: ""}, "unsafe"),
        ({f"f{i}.tf": "" for i in range(501)}, "too many"),
    ],
)
def test_check_files(files: dict[str, str], message: str) -> None:
    with pytest.raises(SourceScanError, match=message):
        check_files(files)


def _results(**overrides: CommandResult | None) -> dict[str, CommandResult | None]:
    base: dict[str, CommandResult | None] = {
        name: CommandResult(name, 0, "", "", False, 1) for name in ("plan_override", "plan_init", "plan_plan")
    }
    base["plan_show"] = CommandResult("plan_show", 0, json.dumps(PLAN), "", False, 1)
    base.update(overrides)
    return base


def test_read_plan_success_and_counts() -> None:
    results = _results()
    document, error = _read_plan(results.get)
    assert error is None and document is not None
    assert _plan_counts(document) == {"add": 25, "change": 0, "destroy": 0}


@pytest.mark.parametrize(
    ("overrides", "step"),
    [
        (
            {"plan_init": CommandResult("plan_init", 1, "", "Error: registry unreachable", False, 1)},
            "plan_init",
        ),
        ({"plan_plan": CommandResult("plan_plan", 124, "", "", True, 1)}, "plan_plan"),
        ({"plan_show": CommandResult("plan_show", 0, '{"truncated', "", False, 1)}, "plan_show"),
        (
            {"plan_show": CommandResult("plan_show", 0, '{"format_version": "1.2"}', "", False, 1)},
            "plan_show",
        ),
        ({"plan_override": None}, "plan_override"),
    ],
)
def test_read_plan_failures_name_the_step(overrides: dict[str, CommandResult | None], step: str) -> None:
    document, error = _read_plan(_results(**overrides).get)
    assert document is None and error is not None and error["step"] == step


PLUGIN_CACHE = os.path.expanduser("~/.terraform.d/plugin-cache")


@pytest.mark.skipif(
    shutil.which("terraform") is None or not os.path.isdir(PLUGIN_CACHE),
    reason="needs terraform and a provider plugin cache",
)
async def test_local_plan_of_the_orders_repository_is_credential_free() -> None:
    """The real thing: the local sandbox plans the fixture repo with the mock-credential override."""
    snapshot = await MockRepoSource().fetch("octopoda-examples/orders-infra", branch="main", root_path=".")
    plan = ScanPlan(
        run_id="t",
        workspace_id="ws_00000000000000000000000000",
        org_id="o",
        architecture_id="a",
        project_id="p",
        version_id="",
        graph_revision=0,
        observed_at="",
        sandbox_backend="local",
        files=snapshot.files,
        commands=plan_commands(iac="terraform", plugin_dir=PLUGIN_CACHE),
        addresses={},
        source_addresses={},
    )
    result = await LocalSandbox().run(plan)
    document, error = _read_plan(result.command)
    assert error is None, error
    assert document is not None and len(document["resource_changes"]) == 25
