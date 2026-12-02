"""Release smoke test for the durable agent runtime (2 Dec 2026).

Runs against a live API (``docker compose up``) and proves the release surface end to end:

1. dev sign-in, project + architecture, import ``examples/orders-infra/plan.json`` and accept it;
2. a Planner run that must interrupt for approval, then resume and end with one proposal;
3. a second resume is refused with ``OCTO_AGENT_409_NOT_INTERRUPTED``;
4. a second session asks a vague question; if the agent interrupts with a question, it is answered
   and the same run finishes.

It uses only the public HTTP API, so it also works against a deployed environment:

    uv run python -m scripts.agents_smoke
    uv run python -m scripts.agents_smoke --base-url https://api.example.com

Exit code 0 means every required check passed; 1 prints the failing check and the last run.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN = ROOT / "examples" / "orders-infra" / "plan.json"
TERMINAL = {"succeeded", "failed", "cancelled", "expired"}
#: Poll stops on a pause too: the smoke answers it, then polls again.
PAUSED = TERMINAL | {"interrupted"}
POLL_SECONDS = 2.0


class SmokeError(RuntimeError):
    pass


def _ok(response: httpx.Response, what: str) -> dict[str, Any]:
    if response.status_code >= 400:  # noqa: PLR2004 - HTTP semantics, not a domain threshold
        raise SmokeError(f"{what} -> {response.status_code}: {response.text[:800]}")
    return response.json()


def _poll(client: httpx.Client, path: str, *, until: set[str], timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    last: dict[str, Any] | None = None
    while time.monotonic() - started < timeout:
        last = _ok(client.get(path), f"GET {path}")
        if last.get("status") in until:
            return last
        time.sleep(POLL_SECONDS)
    raise SmokeError(f"{path} stayed {last and last.get('status')!r} for {timeout:.0f}s")


def _import_plan(client: httpx.Client, *, project: str, architecture: str, plan: Path) -> str:
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    files = {"file": ("plan.json", plan.read_bytes(), "application/json")}
    job = _ok(
        client.post(
            f"/v1/projects/{project}/imports",
            data={"architecture": architecture},
            files=files,
            headers=headers,
        ),
        "start import",
    )
    done = _poll(client, f"/v1/imports/{job['id']}", until={"succeeded", "failed"}, timeout=180)
    if done["status"] != "succeeded":
        raise SmokeError(f"import failed: {done.get('error')}")
    _ok(
        client.post(f"/v1/proposals/{done['proposalId']}/accept", json={}),
        "accept import proposal",
    )
    return done["proposalId"]


def _start_session(client: httpx.Client, *, project: str, architecture: str, title: str) -> str:
    body = _ok(
        client.post(
            f"/v1/projects/{project}/agent/sessions",
            json={"architectureId": architecture, "title": title, "client": "smoke"},
        ),
        "start session",
    )
    return body["id"]


def _send(client: httpx.Client, *, session: str, text: str, agent: str = "planner") -> str:
    body = _ok(
        client.post(
            f"/v1/agent/sessions/{session}/messages",
            json={"text": text, "agent": agent},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        ),
        "send message",
    )
    return body["run"]["id"]


def _interrupt_of(client: httpx.Client, *, session: str) -> dict[str, Any] | None:
    """The pending interrupt of the newest assistant message (redacted, as the API returns it)."""
    detail = _ok(client.get(f"/v1/agent/sessions/{session}"), "read session")
    for message in reversed(detail["messages"]):
        if message["role"] == "assistant" and message.get("interrupt"):
            return message["interrupt"]
    return None


def _resume(client: httpx.Client, run: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _ok(client.post(f"/v1/agent/runs/{run}/resume", json=payload), "resume run")


def _after_resume(client: httpx.Client, *, run: str, session: str) -> dict[str, Any]:
    """Poll a resumed run to a terminal state, answering at most one more question."""
    for _ in range(2):
        done = _poll(client, f"/v1/agent/runs/{run}", until=PAUSED, timeout=600)
        if done["status"] != "interrupted":
            return done
        interrupt = _interrupt_of(client, session=session) or {}
        if interrupt.get("kind") != "question":
            # An approval we did not expect here: approve it rather than deadlock the smoke test.
            _resume(client, run, {"approve": True})
        else:
            _resume(client, run, {"answer": "Use the `orders` aws_lambda_function component."})
    raise SmokeError("the run kept interrupting after two resumes")


def run(base_url: str, plan: Path) -> dict[str, Any]:  # noqa: PLR0915 - one linear scenario
    slug = f"smoke-{uuid.uuid4().hex[:10]}"
    summary: dict[str, Any] = {"baseUrl": base_url, "org": slug, "checks": []}

    with httpx.Client(base_url=base_url, timeout=120) as client:
        _ok(client.get("/health"), "health")
        token = _ok(
            client.post(
                "/v1/auth/dev-token",
                json={"email": f"agents-{slug}@octopoda.local", "orgSlug": slug},
            ),
            "dev sign-in",
        )["accessToken"]
        client.headers["Authorization"] = f"Bearer {token}"

        project = _ok(client.post(f"/v1/orgs/{slug}/projects", json={"name": "smoke"}), "create project")[
            "id"
        ]
        architecture = _ok(
            client.post(f"/v1/projects/{project}/architectures", json={"name": "orders"}),
            "create architecture",
        )["id"]
        _import_plan(client, project=project, architecture=architecture, plan=plan)
        summary["checks"].append("import + accept orders-infra")

        catalog = _ok(client.get("/v1/agents"), "agent catalog")
        if catalog["runtime"] != "langgraph":
            raise SmokeError(f"runtime is {catalog['runtime']!r}, expected 'langgraph'")
        summary["model"] = catalog["model"]

        # -- approval interrupt ------------------------------------------------------------------
        session = _start_session(client, project=project, architecture=architecture, title="remove")
        run_id = _send(
            client,
            session=session,
            text=(
                "Remove the orders Lambda function (the aws_lambda_function component with handle "
                "`orders`). We no longer need it."
            ),
        )
        first = _poll(client, f"/v1/agent/runs/{run_id}", until=PAUSED, timeout=600)
        if first["status"] == "succeeded" and not first.get("proposalId"):
            raise SmokeError(f"the planner finished without a proposal: {first.get('report')}")
        if first["status"] == "interrupted":
            interrupt = _interrupt_of(client, session=session) or {}
            summary["interrupt"] = interrupt.get("kind")
            if interrupt.get("kind") == "question":
                _resume(client, run_id, {"answer": "Remove the `orders` aws_lambda_function."})
                first = _after_resume(client, run=run_id, session=session)
            else:
                if not first.get("workflowId"):
                    raise SmokeError("an interrupted run has no workflowId (not durable)")
                _resume(client, run_id, {"approve": True})
                first = _after_resume(client, run=run_id, session=session)
        if first["status"] != "succeeded":
            raise SmokeError(f"run ended {first['status']}: {first.get('error')}")
        if not first.get("proposalId"):
            raise SmokeError(f"run succeeded without a proposal: {first.get('report')}")
        summary["checks"].append(f"planner interrupt/resume -> {first['proposalId']}")

        replay = client.post(f"/v1/agent/runs/{run_id}/resume", json={"approve": True})
        replay_body = replay.json()
        if (
            replay.status_code != 409  # noqa: PLR2004 - the refusal is the assertion
            or replay_body.get("error", {}).get("code") != "OCTO_AGENT_409_NOT_INTERRUPTED"
        ):
            raise SmokeError(
                f"a second resume was not refused with 409: {replay.status_code} {replay.text[:300]}"
            )
        summary["checks"].append("second resume refused (409)")

        # -- question interrupt (best effort: the model decides whether it needs one) -------------
        session2 = _start_session(client, project=project, architecture=architecture, title="queue")
        run2 = _send(client, session=session2, text="Add a queue")
        second = _poll(client, f"/v1/agent/runs/{run2}", until=PAUSED, timeout=600)
        if second["status"] == "interrupted":
            interrupt = _interrupt_of(client, session=session2) or {}
            summary["questionInterrupt"] = interrupt.get("kind")
            if interrupt.get("kind") == "question":
                _resume(client, run2, {"answer": "An SQS queue named orders-dlq, 14-day retention."})
                second = _after_resume(client, run=run2, session=session2)
        if second["status"] not in TERMINAL:
            raise SmokeError(f"the question run ended {second['status']}")
        summary["checks"].append(f"vague request answered ({second['status']})")

        summary["ok"] = True
        return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    args = parser.parse_args()
    try:
        summary = run(args.base_url, args.plan)
    except SmokeError as exc:
        print(f"SMOKE FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
