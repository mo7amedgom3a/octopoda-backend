"""Contract fixtures shared with the execution engine and the sandbox child workflow."""

import json
from pathlib import Path
from typing import Any

from app.modules.evidence.workflows.workflows import sandbox_child_input

FIXTURES = Path(__file__).parents[1] / "contract" / "execution"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def test_write_files_contract_is_snake_case() -> None:
    request = fixture("write_files_request.json")
    assert set(request) == {"workspace_id", "files"}
    assert set(request["files"][0]) <= {"path", "content", "mode"}
    result = fixture("write_files_result.json")
    assert set(result) == {"workspace_id", "files_written", "bytes_written"}


def test_evidence_child_input_matches_the_sandbox_contract() -> None:
    expected = fixture("sandbox_run_request.json")
    plan = {
        "org_id": expected["org_id"],
        "project_id": expected["project_id"],
        "files": expected["files"],
        "commands": expected["commands"],
    }
    params = {
        "run_id": expected["run_id"],
        "actor": expected["user"],
        "ttl_seconds": expected["ttl_seconds"],
        "execution_task_queue": expected["execution_task_queue"],
    }
    assert sandbox_child_input(plan, params) == expected
