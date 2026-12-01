"""Sanitized raw artifacts: secrets stripped and local storage round-trips."""

import json

from app.core.config import Settings
from app.modules.evidence.application.artifacts import sanitize
from app.modules.evidence.domain.value_objects import Tool
from app.modules.evidence.infrastructure.artifacts import EvidenceArtifactStore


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
