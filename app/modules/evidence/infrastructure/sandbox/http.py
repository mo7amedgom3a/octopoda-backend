"""HTTP sandbox: run a scan on the execution node over its public scan API.

Used when the control plane and the node are separate hosts and do not share Temporal
(``EVIDENCE_SANDBOX_BACKEND=http``). The node provisions the sandbox, writes the rendered HCL,
runs the commands and destroys it; this client only sends the plan and maps the result back into
the same ``SandboxResult`` the local and Temporal paths produce, so the pipeline is unchanged.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.core.logging import get_logger
from app.modules.evidence.ports.outbound import SandboxResult, ScanPlan

log = get_logger(__name__)

SCAN_PATH = "/exec/v1/scans"
IMAGE_KEY = "scanner"


class HttpSandbox:
    def __init__(
        self,
        *,
        url: str,
        token: str,
        timeout_seconds: float = 900.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = url
        self._token = token
        self._timeout = timeout_seconds
        self._client = client

    def payload(self, plan: ScanPlan) -> dict[str, Any]:
        return {
            "run_id": plan.run_id,
            "workspace_id": plan.workspace_id,
            "image_key": plan.image_key or IMAGE_KEY,
            "files": dict(plan.files),
            "commands": [command.to_payload() for command in plan.commands],
        }

    async def run(self, plan: ScanPlan) -> SandboxResult:
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            if self._client is not None:
                response = await self._client.post(
                    self._url, json=self.payload(plan), headers=headers, timeout=self._timeout
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(self._url, json=self.payload(plan), headers=headers)
        except httpx.HTTPError as exc:
            log.warning("evidence.http_sandbox.unreachable", run_id=plan.run_id, error=str(exc))
            return SandboxResult(commands=(), error=f"scan sandbox unreachable: {exc}")

        if response.status_code == httpx.codes.UNAUTHORIZED:
            log.warning("evidence.http_sandbox.unauthorized", run_id=plan.run_id)
            return SandboxResult(commands=(), error="the scan sandbox rejected the service token")

        try:
            data = response.json()
        except ValueError:
            return SandboxResult(
                commands=(),
                error=f"scan sandbox returned HTTP {response.status_code} with a non-JSON body",
            )

        result = SandboxResult.from_payload(data)
        if response.status_code >= httpx.codes.BAD_REQUEST and not result.error:
            return SandboxResult(
                commands=result.commands,
                workspace_id=result.workspace_id,
                node_id=result.node_id,
                error=f"scan sandbox returned HTTP {response.status_code}",
            )
        if result.error:
            log.warning(
                "evidence.http_sandbox.error",
                run_id=plan.run_id,
                workspace_id=result.workspace_id,
                error=result.error,
            )
        return result


__all__ = ["HttpSandbox"]
