"""The repository sandbox: argv allowlist, write policy and a real local session."""

from __future__ import annotations

import uuid

import pytest

from app.modules.evidence.application.command_policy import (
    CommandNotAllowedError,
    check_command,
    check_write,
)
from app.modules.evidence.infrastructure.sandbox.session import RepoSandbox
from app.modules.evidence.ports.inbound import SandboxCommandRequest, SandboxSessionRequest

# --- the command policy -------------------------------------------------------------------------


def test_read_only_commands_are_allowed() -> None:
    for argv in (("ls", "-la", "infra"), ("rg", "-n", "module", "."), ("cat", "main.tf")):
        assert check_command(argv).argv == argv


def test_terraform_subcommands_are_limited() -> None:
    assert check_command(("tofu", "plan", "-refresh=false")).argv[:2] == ("tofu", "plan")
    with pytest.raises(CommandNotAllowedError):
        check_command(("tofu", "apply"))
    with pytest.raises(CommandNotAllowedError):
        check_command(("tofu", "destroy"))


def test_unknown_binaries_and_shells_are_refused() -> None:
    for argv in (("sh", "-c", "ls"), ("bash", "-c", "ls"), ("curl", "x"), ("rm", "-rf", ".")):
        with pytest.raises(CommandNotAllowedError):
            check_command(argv)


def test_writing_arguments_are_refused() -> None:
    with pytest.raises(CommandNotAllowedError):
        check_command(("find", ".", "-delete"))
    with pytest.raises(CommandNotAllowedError):
        check_command(("grep", "-i", "x", "."))  # -i is fine for grep? it is a read flag


def test_an_escaping_cwd_is_refused() -> None:
    with pytest.raises(CommandNotAllowedError):
        check_command(("ls",), cwd="../etc")
    assert check_command(("ls",), cwd="infra/prod").cwd == "infra/prod"


def test_only_terraform_inputs_under_the_watched_folders_are_writable() -> None:
    assert check_write("infra/main.tf", "x", roots=("infra",)) == "infra/main.tf"
    for path in ("infra/run.sh", "infra/.github/workflows/ci.yml", "app/main.tf", "infra/../x.tf"):
        with pytest.raises(CommandNotAllowedError):
            check_write(path, "x", roots=("infra",))
    with pytest.raises(CommandNotAllowedError):
        check_write("infra/big.tf", "x" * (256 * 1024 + 1), roots=("infra",))


# --- the local session --------------------------------------------------------------------------


def session_request(files: dict[str, str] | None = None) -> SandboxSessionRequest:
    return SandboxSessionRequest(
        run_id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        architecture_id=uuid.uuid4(),
        files=files or {"main.tf": 'resource "null_resource" "x" {}\n', "README.md": "# hi\n"},
        root_path=".",
        roots=(".",),
    )


async def test_a_local_session_runs_commands_and_keeps_its_files() -> None:
    sandbox = RepoSandbox(backend="local")
    session = await sandbox.open(session_request())
    try:
        listing = await sandbox.exec(session, SandboxCommandRequest(id="ls", argv=("ls", "-1")))
        assert listing.exit_code == 0 and "main.tf" in listing.stdout
        await sandbox.write(session, {"main.tf": 'resource "null_resource" "y" {}\n'})
        read = await sandbox.read(session, ["main.tf", "missing.tf"])
        assert "y" in read["main.tf"] and "missing.tf" not in read
        again = await sandbox.exec(session, SandboxCommandRequest(id="cat", argv=("cat", "main.tf")))
        assert again.exit_code == 0 and "y" in again.stdout
    finally:
        await sandbox.close(session)
    with pytest.raises(CommandNotAllowedError):
        await sandbox.exec(session, SandboxCommandRequest(id="ls", argv=("ls",)))


async def test_a_session_refuses_a_forbidden_command_and_an_unsafe_write() -> None:
    sandbox = RepoSandbox(backend="local")
    session = await sandbox.open(session_request())
    try:
        with pytest.raises(CommandNotAllowedError):
            await sandbox.exec(session, SandboxCommandRequest(id="rm", argv=("rm", "-rf", ".")))
        with pytest.raises(CommandNotAllowedError):
            await sandbox.write(session, {"run.sh": "rm -rf /"})
        with pytest.raises(CommandNotAllowedError):
            await sandbox.write(session, {"../escape.tf": "x"})
    finally:
        await sandbox.close(session)


async def test_the_session_output_is_capped() -> None:
    sandbox = RepoSandbox(backend="local")
    session = await sandbox.open(session_request({"main.tf": "x" * 40_000}))
    try:
        result = await sandbox.exec(session, SandboxCommandRequest(id="cat", argv=("cat", "main.tf")))
        assert len(result.stdout) < 20_000
        assert "truncated" in result.stdout
    finally:
        await sandbox.close(session)
