"""A5 cost skill: cost drivers from the real estimate, saving candidates with a delta.

The estimate and the proposal delta are real (evidence + in-house cost engine). The saving rules
are a fixed table: Graviton for Lambda/RDS, log retention, NAT → gateway-endpoint advice.
"""

from __future__ import annotations

from typing import Any

from app.modules.agents.application.skills.base import Draft, SkillContext, money, update_op

AGENT = "cost"
LOG_DAYS = 30
_GRAVITON_RDS = {"db.t3.": "db.t4g.", "db.m5.": "db.m6g.", "db.r5.": "db.r6g."}


async def analyze(ctx: SkillContext) -> Draft:
    estimate = await ctx.call("get_estimate")
    components = await ctx.components()
    by_id = {component["id"]: component for component in components}
    total = estimate.get("totalCents")
    drivers = [
        f"{line['label']}"
        + (f" (`{by_id[line['componentId']]['handle']}`)" if line.get("componentId") in by_id else "")
        + f": {money(line['monthlyCents'])}/month"
        for line in (estimate.get("lines") or [])[:5]
        if line.get("monthlyCents")
    ]
    await ctx.step("plan", AGENT, totalCents=total, drivers=len(drivers))
    ops: list[dict[str, Any]] = []
    notes: list[str] = []
    advice: list[str] = []
    for component in components:
        overrides = component.get("overrides") or {}
        kind = component["kind"]
        if kind == "aws_lambda_function" and "arm64" not in (overrides.get("architectures") or []):
            ops.append(update_op(component["id"], "architectures", ["arm64"]))
            notes.append(f"`{component['handle']}`: run on Graviton (arm64), about 20% cheaper per GB-second")
        elif kind == "aws_db_instance":
            size = str(overrides.get("instance_class") or "")
            for old, new in _GRAVITON_RDS.items():
                if size.startswith(old):
                    ops.append(update_op(component["id"], "instance_class", size.replace(old, new, 1)))
                    smaller = size.replace(old, new, 1)
                    notes.append(f"`{component['handle']}`: {size} → {smaller} (Graviton, ~10% cheaper)")
                    break
        elif kind == "aws_cloudwatch_log_group":
            days = overrides.get("retention_in_days")
            if days is None or int(days) > LOG_DAYS:
                ops.append(update_op(component["id"], "retention_in_days", LOG_DAYS))
                notes.append(
                    f"`{component['handle']}`: keep logs {LOG_DAYS} days instead of {days or 'forever'}"
                )
        elif kind == "aws_nat_gateway" and any(item["kind"] == "aws_s3_bucket" for item in components):
            advice.append(
                f"`{component['handle']}`: route S3 traffic through a gateway VPC endpoint "
                "to avoid NAT data charges"
            )
    if total is None:
        advice.insert(0, "No cost estimate yet: run a scan to price this architecture.")
    await ctx.step("propose", AGENT, savings=len(ops))
    return Draft(
        AGENT,
        ops=ops,
        notes=notes,
        op_notes=dict(enumerate(notes)),  # one note per op
        advice=advice,
        data={"totalCents": total, "drivers": drivers},
    )
