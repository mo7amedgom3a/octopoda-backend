"""Sanitized raw artifacts: secrets stripped and local storage round-trips."""

import json

from app.core.config import Settings
from app.modules.evidence.application.artifacts import (
    TERMINAL_LOG_MAX_BYTES,
    redact_text,
    sanitize,
    terminal_log,
)
from app.modules.evidence.domain.value_objects import Tool
from app.modules.evidence.infrastructure.artifacts import EvidenceArtifactStore
from app.modules.evidence.ports.outbound import CommandResult, SandboxCommand


def test_checkov_artifact_drops_code_and_evaluations() -> None:
    raw = json.dumps(
        {
            "results": {
                "failed_checks": [
                    {
                        "check_id": "CKV_AWS_1",
                        "check_name": "rule",
                        "severity": "HIGH",
                        "resource": "aws_s3_bucket.x",
                        "code_block": [{"line": "password = 'hunter2'"}],
                        "evaluations": {"password": "hunter2"},
                        "check_result": {"result": "FAILED"},
                    }
                ]
            }
        }
    )
    payload = sanitize(Tool.CHECKOV, raw)
    assert b"hunter2" not in payload
    decoded = json.loads(payload)
    assert decoded["results"]["failed_checks"][0]["check_id"] == "CKV_AWS_1"
    assert "code_block" not in decoded["results"]["failed_checks"][0]


def test_trivy_and_tflint_artifacts_drop_source() -> None:
    trivy = {
        "Results": [
            {
                "Target": "main.tf",
                "Misconfigurations": [{"ID": "AVD-1", "CauseMetadata": {"Code": {"Lines": ["hunter2"]}}}],
            }
        ]
    }
    assert b"hunter2" not in sanitize(Tool.TRIVY, json.dumps(trivy))

    tflint = {
        "issues": [
            {
                "rule": {"name": "aws_x"},
                "message": "bad",
                "callers": [{"code": "hunter2"}],
            }
        ]
    }
    assert b"hunter2" not in sanitize(Tool.TFLINT, json.dumps(tflint))


def test_opa_artifact_keeps_only_safe_metadata() -> None:
    raw = [
        {
            "filename": "main.tf",
            "namespace": "org.policy",
            "failures": [
                {
                    "msg": "denied",
                    "metadata": {"rule": "OCTO_1", "severity": "high", "secret": "hunter2"},
                }
            ],
        }
    ]
    payload = sanitize(Tool.OPA, json.dumps(raw))
    assert b"hunter2" not in payload
    metadata = json.loads(payload)[0]["failures"][0]["metadata"]
    assert metadata == {"rule": "OCTO_1", "severity": "high"}


async def test_local_artifact_store_round_trip(tmp_path) -> None:
    settings = Settings(
        environment="test",
        artifacts_dir=str(tmp_path),
        r2_endpoint_url=None,
        r2_access_key_id=None,
        r2_secret_access_key=None,
        s3_endpoint_url=None,
    )
    store = EvidenceArtifactStore(settings)
    data = b'{"ok":true}'
    reference = await store.put("evidence/runs/run_1/checkov.json", data)

    assert store.backend == "local"
    assert reference.size_bytes == len(data)
    assert await store.read(reference) == data
    assert await store.signed_url(reference, ttl_seconds=60) is None


def _result(command_id: str, stdout: str = "", stderr: str = "", code: int = 0) -> CommandResult:
    return CommandResult(
        id=command_id, exit_code=code, stdout=stdout, stderr=stderr, timed_out=False, duration_ms=1250
    )


def test_terminal_log_reads_like_the_shell_session() -> None:
    commands = (
        SandboxCommand(id="fmt", argv=("tofu", "fmt", "-check", "-recursive")),
        SandboxCommand(id="trivy", argv=("trivy", "config", ".", "--format", "json")),
        SandboxCommand(id="tflint", argv=("tflint",)),
    )
    results = (
        _result("fmt", stdout="main.tf\n", code=3),
        _result("trivy", stdout=json.dumps({"code": "password = 'hunter2'"})),
    )
    log = terminal_log(commands, results, notes={"trivy": "2 findings"}).decode()

    assert log.startswith("$ tofu fmt -check -recursive\nmain.tf\n[exit 3 · 1.2s]\n")
    # A tool document is summarised, never copied: it can carry source snippets.
    assert "hunter2" not in log
    assert "of JSON output kept as a sanitized artifact · 2 findings]" in log
    assert "$ tflint\n[not run]" in log


def test_any_json_report_is_summarised_never_copied() -> None:
    commands = (
        SandboxCommand(id="checkov", argv=("checkov", "-d", ".")),
        SandboxCommand(id="custom", argv=("tool",)),
    )
    report = json.dumps({"results": {"failed_checks": [{"code_block": "password = 'hunter2'"}]}})
    results = (_result("checkov", stdout=report, code=1), _result("custom", stdout=f"  {report}\n"))
    log = terminal_log(commands, results, notes={"checkov_filter": "1 finding"}).decode()

    assert "hunter2" not in log
    assert "kept as a sanitized artifact · 1 finding]" in log
    assert log.count("kept as a sanitized artifact") == 2


def test_terminal_log_redacts_and_caps() -> None:
    noisy = "AKIAABCDEFGHIJKLMNOP password=hunter2 account 123456789012\n" + "x" * (400 * 1024)
    commands = tuple(SandboxCommand(id=f"c{i}", argv=("echo",)) for i in range(12))
    results = tuple(_result(f"c{i}", stderr=noisy, code=1) for i in range(12))
    log = terminal_log(commands, results, error="node lost")

    assert len(log) <= TERMINAL_LOG_MAX_BYTES
    assert log.endswith(b"[log truncated]\n")
    text = log.decode()
    assert "AKIA" not in text and "hunter2" not in text and "123456789012" not in text
    assert "more characters not kept" in text


def test_redact_text_keeps_ordinary_output() -> None:
    assert redact_text("Success! The configuration is valid.") == "Success! The configuration is valid."
    assert redact_text('token = "abc"') == "token = [redacted]"
