"""The local sandbox and the scan plan: env scrubbing, path guards, commands and serialization."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.modules.evidence.application.scan import build_commands
from app.modules.evidence.infrastructure.sandbox.local import (
    LocalSandbox,
    UnsafeSandboxPathError,
)
from app.modules.evidence.ports.outbound import SandboxCommand, ScanPlan


def plan(files: dict[str, str], commands: tuple[SandboxCommand, ...]) -> ScanPlan:
    return ScanPlan(
        run_id=str(uuid4()),
        workspace_id="ws_00000000000000000000000000",
        org_id=str(uuid4()),
        architecture_id=str(uuid4()),
        project_id=str(uuid4()),
        version_id=str(uuid4()),
        graph_revision=1,
        observed_at=datetime(2026, 11, 30, tzinfo=UTC).isoformat(),
        sandbox_backend="local",
        files=files,
        commands=commands,
        addresses={},
        source_addresses={},
    )


def test_scan_plan_payload_round_trip() -> None:
    original = plan(
        {"main.tf": 'resource "null_resource" "x" {}'},
        (SandboxCommand(id="fmt", argv=("tofu", "fmt"), env=("A=B",)),),
    )
    restored = ScanPlan.from_payload(original.to_payload())
    assert restored == original


def test_build_commands_uses_checkov_json_without_a_shell() -> None:
    commands = build_commands(backend="execution", fmt_timeout=10, checkov_timeout=20)
    checkov = next(command for command in commands if command.id == "checkov")
    assert checkov.argv[0] == "checkov"
    assert "--output" in checkov.argv and "json" in checkov.argv
    assert "--skip-download" in checkov.argv
    assert checkov.timeout_seconds == 20
    fmt = next(command for command in commands if command.id == "fmt")
    assert fmt.argv[0] == "tofu"


async def test_local_sandbox_runs_a_command_in_the_workspace_and_scrubs_the_env() -> None:
    sandbox = LocalSandbox()
    result = await sandbox.run(
        plan(
            {"main.tf": "hello"},
            (
                SandboxCommand(id="cat", argv=("cat", "main.tf"), timeout_seconds=10),
                SandboxCommand(id="env", argv=("sh", "-c", "env"), timeout_seconds=10),
                SandboxCommand(id="exit", argv=("sh", "-c", "exit 3"), timeout_seconds=10),
            ),
        )
    )

    assert result.error is None
    assert result.command("cat") is not None
    assert result.command("cat").stdout == "hello"
    env_output = result.command("env")
    assert env_output is not None
    assert "AWS_" not in env_output.stdout
    assert result.command("exit") is not None
    assert result.command("exit").exit_code == 3


async def test_local_sandbox_reports_a_missing_tool_and_a_timeout() -> None:
    sandbox = LocalSandbox()
    result = await sandbox.run(
        plan(
            {},
            (
                SandboxCommand(id="missing", argv=("definitely-not-a-tool-xyz",), timeout_seconds=10),
                SandboxCommand(id="slow", argv=("sh", "-c", "sleep 2"), timeout_seconds=1),
            ),
        )
    )
    missing = result.command("missing")
    slow = result.command("slow")
    assert missing is not None and missing.exit_code == 127
    assert slow is not None and slow.timed_out is True and slow.exit_code == 124


async def test_local_sandbox_refuses_a_path_traversal() -> None:
    sandbox = LocalSandbox()
    result = await sandbox.run(plan({"../escape.tf": "x"}, ()))
    assert result.error is not None
    assert "escape" in result.error


def test_unsafe_path_error_is_a_value_error() -> None:
    with pytest.raises(ValueError):
        raise UnsafeSandboxPathError("../x")
