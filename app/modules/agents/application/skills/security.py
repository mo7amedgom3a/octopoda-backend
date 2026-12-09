"""A4 security skill: scan the current architecture, explain the findings, fix the rule types it knows.

The findings come from a fresh sandbox scan of the head (``skills.scan``: Checkov on the rendered
Terraform), not from whatever version was scanned last; the stored findings are the fallback when
the sandbox is unavailable. ``FIXES`` maps a rule to a set of override changes on the finding's
component; unknown rules are explained, not fixed.
"""

from __future__ import annotations

from typing import Any

from app.modules.agents.application.skills import scan
from app.modules.agents.application.skills.base import Draft, SkillContext, update_op

AGENT = "security"
SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")

#: rule id → (component kind, overrides, why). Unknown rules are explained, not fixed.
_KMS = [{"rule": [{"apply_server_side_encryption_by_default": [{"sse_algorithm": "aws:kms"}]}]}]
FIXES: dict[str, tuple[str, dict[str, Any], str]] = {
    # Values follow the catalog's provider JSON schema (Terraform blocks are one-item lists).
    "CKV_AWS_19": (
        "aws_s3_bucket",
        {"server_side_encryption_configuration": _KMS},
        "encrypt objects with KMS",
    ),
    "CKV_AWS_145": (
        "aws_s3_bucket",
        {"server_side_encryption_configuration": _KMS},
        "encrypt objects with KMS",
    ),
    "CKV_AWS_21": ("aws_s3_bucket", {"versioning": [{"enabled": True}]}, "keep object versions"),
    "CKV_AWS_27": ("aws_sqs_queue", {"sqs_managed_sse_enabled": True}, "encrypt messages at rest"),
    "CKV_AWS_16": ("aws_db_instance", {"storage_encrypted": True}, "encrypt database storage"),
    "CKV_AWS_17": ("aws_db_instance", {"publicly_accessible": False}, "keep the database private"),
    "CKV_AWS_157": ("aws_db_instance", {"multi_az": True}, "run the database in two AZs"),
    "CKV_AWS_293": ("aws_db_instance", {"deletion_protection": True}, "protect the database from deletion"),
    "CKV_AWS_118": ("aws_db_instance", {"monitoring_interval": 60}, "enable enhanced monitoring"),
    "CKV_AWS_50": ("aws_lambda_function", {"tracing_config": [{"mode": "Active"}]}, "enable X-Ray tracing"),
    "CKV_AWS_115": ("aws_lambda_function", {"reserved_concurrent_executions": 100}, "cap concurrency"),
    "CKV_AWS_338": ("aws_cloudwatch_log_group", {"retention_in_days": 365}, "keep logs for a year"),
    "CKV_AWS_66": ("aws_cloudwatch_log_group", {"retention_in_days": 365}, "set a log retention"),
    "CKV_AWS_150": ("aws_lb", {"enable_deletion_protection": True}, "protect the load balancer"),
    "CKV_AWS_131": ("aws_lb", {"drop_invalid_header_fields": True}, "drop invalid HTTP headers"),
}


async def analyze(ctx: SkillContext) -> Draft:
    findings, summary = await scan.current_findings(ctx, AGENT)
    await ctx.step("plan", AGENT, findings=len(findings), source=summary.get("source"))
    if not findings:
        return Draft(
            AGENT,
            advice=[scan.describe(summary)],
            data={"findings": 0, "scan": summary},
        )
    components = await ctx.by_id()
    counts = {level: sum(1 for item in findings if item.get("severity") == level) for level in SEVERITY_ORDER}
    ranked = sorted(
        findings, key=lambda item: (SEVERITY_ORDER.index(item.get("severity", "info")), item["ruleId"])
    )
    ops: list[dict[str, Any]] = []
    notes: list[str] = []
    op_notes: dict[int, str] = {}
    advice: list[str] = []
    seen: set[tuple[str, str]] = set()
    fixed_rules: set[str] = set()
    for item in ranked:
        component = components.get(item.get("componentId") or "")
        fix = FIXES.get(item["ruleId"])
        if component is None or fix is None or component["kind"] != fix[0]:
            continue
        note = f"`{component['handle']}`: {fix[2]} ({item['ruleId']})"
        for key, value in fix[1].items():
            if (component["id"], key) in seen or component.get("overrides", {}).get(key) == value:
                continue
            seen.add((component["id"], key))
            op_notes[len(ops)] = note
            ops.append(update_op(component["id"], key, value))
        notes.append(note)
        fixed_rules.add(item["ruleId"])
    for item in ranked[:5]:
        if item["ruleId"] not in fixed_rules:
            where = components.get(item.get("componentId") or "", {}).get("handle", "architecture")
            advice.append(
                f"{item['severity']}: {item['title']} on `{where}` ({item['ruleId']}) — needs a manual change"
            )
    await ctx.step("propose", AGENT, fixes=len(ops), rules=sorted(fixed_rules))
    return Draft(
        AGENT,
        ops=ops,
        notes=notes,
        op_notes=op_notes,
        advice=[scan.describe(summary), *advice],
        data={
            "findings": len(findings),
            "bySeverity": counts,
            "fixedRules": sorted(fixed_rules),
            "scan": summary,
        },
    )
