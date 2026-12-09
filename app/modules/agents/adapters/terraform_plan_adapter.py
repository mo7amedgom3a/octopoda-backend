"""``TerraformPlanBackend`` over terraform's ``TerraformPlanPort`` and evidence's ``DraftVerifyPort``.

The planner hands specs around as JSON; this adapter parses them into the terraform module's
``TerraformGenerationSpec`` (a structural error is an issue, like a graph error), renders the
module with the spec and tests it in the sandbox with the generation gate (``fmt``, ``init``,
``validate``, ``tflint``, ``test``). Saving creates a *draft*: approval stays with people.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from app.core.errors import OctopodaError
from app.core.ids import IdPrefix, encode
from app.modules.agents.ports.outbound import JsonDict
from app.modules.evidence.ports.inbound import DraftVerifyPort, DraftVerifyRequest
from app.modules.terraform.ports.inbound import (
    CheckStep,
    TerraformGenerationSpec,
    TerraformPlanPort,
    ValidationReport,
)
from app.shared.authz import ActorContext

INVALID_SPEC = "invalid_spec"
MAX_ISSUES = 30
MAX_LITERAL_CHARS = 200


def parse_spec(spec: JsonDict) -> TerraformGenerationSpec | list[JsonDict]:
    """The spec, or its structural problems as issues (``invalid_spec``, path from the error)."""
    try:
        return TerraformGenerationSpec.model_validate(spec)
    except ValidationError as exc:
        return [
            {
                "severity": "error",
                "code": INVALID_SPEC,
                "path": _path(error.get("loc", ())),
                "message": str(error.get("msg", "invalid"))[:300],
            }
            for error in exc.errors()[:MAX_ISSUES]
        ]


def _path(loc: Any) -> str:
    out = ""
    for part in loc:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out or "spec"


def _literal(value: Any) -> Any:
    text = repr(value)
    return value if len(text) <= MAX_LITERAL_CHARS else text[:MAX_LITERAL_CHARS] + "…"


def _step_of(diagnostic: JsonDict, failed: list[str]) -> str | None:
    """Which sandbox step reported ``diagnostic`` (evidence's summaries name it), else the first failure."""
    summary = str(diagnostic.get("summary", "")).lower()
    for name, marker in (
        ("tflint", "tflint"),
        ("test", "terraform test"),
        ("init", "init "),
        ("fmt", "formatted"),
    ):
        if marker in summary:
            return name
    return failed[0] if failed else None


def validation_report(outcome: JsonDict, *, bundle_hash: str | None, repairs: int = 0) -> ValidationReport:
    """A sandbox outcome (``verify``'s result) as the plan's stored ``ValidationReport``."""
    raw_steps = list(outcome.get("steps") or [])
    failed = [str(step.get("id")) for step in raw_steps if not step.get("ok")]
    by_step: dict[str, list[dict[str, object]]] = {}
    for item in outcome.get("diagnostics") or []:
        name = _step_of(item, [step for step in failed if step != "test"] or failed)
        if name is not None:
            by_step.setdefault(name, []).append(dict(item))
    steps = [
        CheckStep(
            name=str(step.get("id")),
            ok=bool(step.get("ok")),
            skipped=bool(step.get("skipped")),
            summary=None if step.get("ok") else f"exit {step.get('exitCode')}",
            diagnostics=by_step.get(str(step.get("id")), [])[:20],
        )
        for step in raw_steps
    ]
    return ValidationReport(
        passed=bool(outcome.get("ok")), bundle_hash=bundle_hash, steps=steps, repairs=repairs
    )


class TerraformPlanAdapter:
    def __init__(self, plans: TerraformPlanPort, verifier: DraftVerifyPort | None) -> None:
        self._plans = plans
        self._verifier = verifier

    async def context(self, org_id: UUID, architecture_id: UUID) -> JsonDict:
        try:
            context = await self._plans.context(org_id, architecture_id)
        except OctopodaError as exc:
            return {"error": {"code": exc.code, "message": exc.message}}
        return {
            "headRevision": context.head_revision,
            "components": [
                {
                    "handle": item.handle,
                    "kind": item.kind,
                    "literals": {key: _literal(value) for key, value in item.literals.items()},
                    "wired": list(item.wired),
                    "redacted": list(item.redacted),
                }
                for item in context.components
            ],
            "approved": (
                {
                    "planId": encode(IdPrefix.TERRAFORM_PLAN, context.approved.id),
                    "baseRevision": context.approved.base_revision,
                    "spec": context.approved.spec.model_dump(mode="json", exclude_defaults=True),
                }
                if context.approved is not None
                else None
            ),
            "specSchema": TerraformGenerationSpec.model_json_schema(),
        }

    async def check(self, org_id: UUID, architecture_id: UUID, spec: JsonDict) -> JsonDict:
        parsed = parse_spec(spec)
        if isinstance(parsed, list):
            return {"ok": False, "issues": parsed}
        try:
            head_revision, issues = await self._plans.check(org_id, architecture_id, parsed)
        except OctopodaError as exc:
            return {"error": {"code": exc.code, "message": exc.message}}
        found = [
            {"severity": item.severity, "code": item.code, "path": item.path, "message": item.message}
            for item in issues[:MAX_ISSUES]
        ]
        return {
            "headRevision": head_revision,
            "ok": not any(item["severity"] == "error" for item in found),
            "issues": found,
        }

    async def verify(
        self,
        actor: ActorContext,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        spec: JsonDict,
        *,
        run_id: UUID | None = None,
        on_started: Callable[[], Awaitable[None]] | None = None,
    ) -> JsonDict:
        if self._verifier is None:
            return {"error": {"code": "OCTO_AGENT_503_SANDBOX", "message": "The sandbox is not configured"}}
        parsed = parse_spec(spec)
        if isinstance(parsed, list):
            return {
                "error": {"code": "OCTO_AGENT_422_SPEC", "message": "The spec is not valid"},
                "issues": parsed,
            }
        try:
            module = await self._plans.preview(org_id, architecture_id, parsed)
        except OctopodaError as exc:
            return {"error": {"code": exc.code, "message": exc.message}}
        if on_started is not None:
            await on_started()
        outcome = await self._verifier.verify(
            DraftVerifyRequest(
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
                requested_by=actor.actor,
                files=dict(module.files),
                addresses={address: str(component) for address, component in module.addresses.items()},
                validate=True,
                lint=True,
                test=bool(parsed.tests),
                run_id=run_id,
            )
        )
        if outcome.error is not None:
            return {"error": dict(outcome.error), "logTail": outcome.log}
        result: JsonDict = {
            "ok": outcome.ok,
            "steps": list(outcome.steps),
            "diagnostics": list(outcome.diagnostics),
            "bundleHash": module.bundle_hash,
            "renderDiagnostics": [
                {"level": item.level, "code": item.code, "message": item.message}
                for item in module.diagnostics
                if item.level != "info"
            ][:20],
            "files": len(module.files),
            "logTail": outcome.log,
        }
        result["validation"] = validation_report(result, bundle_hash=module.bundle_hash).model_dump(
            mode="json"
        )
        return result

    async def save(
        self,
        actor: ActorContext,
        architecture_id: UUID,
        spec: JsonDict,
        *,
        base_revision: int,
        summary: str | None,
        validation: JsonDict | None,
        run_id: UUID | None,
    ) -> JsonDict:
        parsed = parse_spec(spec)
        if isinstance(parsed, list):
            return {
                "error": {"code": "OCTO_AGENT_422_SPEC", "message": "The spec is not valid"},
                "issues": parsed,
            }
        report = ValidationReport.model_validate(validation) if validation is not None else None
        plan = await self._plans.save_draft(
            actor,
            architecture_id,
            parsed,
            base_revision=base_revision,
            summary=summary,
            validation=report,
            run_id=run_id,
        )
        return {
            "planId": encode(IdPrefix.TERRAFORM_PLAN, plan.id),
            "status": plan.status.value,
            "baseRevision": plan.base_revision,
        }


__all__ = ["TerraformPlanAdapter", "parse_spec", "validation_report"]
