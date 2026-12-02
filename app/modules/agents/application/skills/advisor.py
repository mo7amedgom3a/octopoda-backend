"""A8 reliability skill: Well-Architected reliability gaps over the real graph (deterministic).

Checks: queues without a dead-letter queue, single-AZ or unprotected databases, short backups,
a VPC with one subnet. Each fixable gap becomes ops; the rest is advice. The LangGraph advisor
uses these as candidates the model curates and explains.
"""

from __future__ import annotations

from typing import Any

from app.modules.agents.application.skills.base import Draft, SkillContext, update_op

AGENT = "advisor"
BACKUP_DAYS = 7


async def analyze(ctx: SkillContext, *, production: bool = True) -> Draft:
    components = await ctx.components()
    handles = {component["handle"] for component in components}
    await ctx.step("plan", AGENT, components=len(components))
    ops: list[dict[str, Any]] = []
    notes: list[str] = []
    advice: list[str] = []
    for component in components:
        overrides = component.get("overrides") or {}
        handle, kind = component["handle"], component["kind"]
        if kind == "aws_sqs_queue" and "dlq" not in handle:
            dlq = f"{handle}-dlq"
            if dlq not in handles and not any(
                other.startswith(handle) and "dlq" in other for other in handles
            ):
                ops.append(
                    {
                        "op": "component.add",
                        "component": {
                            "tempId": f"adv-{dlq}",
                            "handle": dlq,
                            "kind": "aws_sqs_queue",
                            "overrides": {"message_retention_seconds": 1_209_600},
                        },
                    }
                )
                handles.add(dlq)
                notes.append(
                    f"`{handle}`: add dead-letter queue `{dlq}` so poison messages stop retrying forever"
                )
        elif kind == "aws_db_instance":
            if production and not overrides.get("multi_az"):
                ops.append(update_op(component["id"], "multi_az", True))
                notes.append(f"`{handle}`: Multi-AZ standby for automatic failover")
            if int(overrides.get("backup_retention_period") or 0) < BACKUP_DAYS:
                ops.append(update_op(component["id"], "backup_retention_period", BACKUP_DAYS))
                notes.append(f"`{handle}`: keep {BACKUP_DAYS} days of automated backups")
            if production and overrides.get("deletion_protection") is not True:
                ops.append(update_op(component["id"], "deletion_protection", True))
                notes.append(f"`{handle}`: deletion protection")
    for vpc in (component for component in components if component["kind"] == "aws_vpc"):
        subnets = [c for c in components if c["kind"] == "aws_subnet" and c.get("parentId") == vpc["id"]]
        if len(subnets) == 1:
            advice.append(f"`{vpc['handle']}` has a single subnet: add a second AZ for high availability")
    await ctx.step("propose", AGENT, fixes=len(ops))
    return Draft(AGENT, ops=ops, notes=notes, op_notes=dict(enumerate(notes)), advice=advice)
