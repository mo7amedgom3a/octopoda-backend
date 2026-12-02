"""Explicit removal requests (A3): a deterministic ``component.remove`` draft.

The IaC model only *adds* declarations (its prompt forbids redeclaring or removing a handle), so a
request such as "remove the orders Lambda" must not go through model design. This skill recognises
an explicit removal verb and one unambiguous existing handle, and returns a destructive draft. The
A6 gate then allows the removal, and a durable run interrupts for approval before proposing it.

Ambiguity is refused on purpose: no handle, several handles, or a container with live children
returns ``None`` and the run falls back to the normal (non-destructive) design path.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.modules.agents.application.skills.base import Draft, SkillContext

AGENT = "iac"
VERB = re.compile(r"\b(remove|delete|drop|destroy|decommission|get rid of)\b", re.IGNORECASE)
_BACKTICK = re.compile(r"`([^`]+)`")
_TOKEN = re.compile(r"[a-z0-9][a-z0-9-]{1,40}")


def match(text: str, components: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The one component the request explicitly removes, or ``None`` when it is not unambiguous."""
    if not VERB.search(text):
        return None
    by_handle = {
        str(item["handle"]).lower(): item for item in components if item.get("handle") and item.get("id")
    }
    if not by_handle:
        return None
    quoted = {value.strip().lower() for value in _BACKTICK.findall(text)}
    candidates = [item for handle, item in by_handle.items() if handle in quoted]
    if not candidates:
        words = set(_TOKEN.findall(text.lower()))
        candidates = [item for handle, item in by_handle.items() if handle in words]
    if len(candidates) != 1:
        return None
    target = candidates[0]
    # A container with live children cannot be removed by this path: the warehouse would refuse it,
    # and cascading a subtree is a bigger decision than one sentence in a chat.
    if any(item.get("parentId") == target["id"] for item in components):
        return None
    return target


async def detect(ctx: SkillContext) -> dict[str, Any] | None:
    graph = await ctx.graph()
    return match(ctx.request.text, graph.get("components") or [])


async def plan(ctx: SkillContext) -> Draft | None:
    target = await detect(ctx)
    if target is None:
        return None
    graph = await ctx.graph()
    await ctx.step("plan", AGENT, removal=[str(target["handle"])])
    return Draft(
        AGENT,
        ops=[{"op": "component.remove", "targetId": str(target["id"])}],
        notes=[f"Remove `{target['handle']}`"],
        destructive=True,
        base_revision=int(graph.get("revision", 0)),
        data={"rationale": f"The request explicitly removes `{target['handle']}`."},
    )


__all__ = ["AGENT", "detect", "match", "plan"]
