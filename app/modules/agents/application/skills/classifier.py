"""A7 import classifier skill: propose catalog kinds for imported ``generic`` components.

The Terraform importer keeps resources the catalog did not know as ``generic`` (their resource type
in ``terraformType``). When the catalog has since gained that kind, the component can be retyped in
place (``component.retype``: same id, handle, overrides and edges) with high confidence. Anything
else stays generic with a reason; the LangGraph classifier asks the model about those.
"""

from __future__ import annotations

from typing import Any

from app.modules.agents.application.skills.base import Draft, SkillContext

AGENT = "classifier"
GENERIC = "generic"
EXACT_CONFIDENCE = 0.95
MIN_CONFIDENCE = 0.8


def retype_op(component_id: str, type_key: str) -> dict[str, Any]:
    return {"op": "component.retype", "targetId": component_id, "kind": type_key, "previous": GENERIC}


async def catalog_keys(ctx: SkillContext) -> set[str]:
    kinds = (await ctx.call("list_kinds")).get("kinds", [])
    return {
        str(kind.get("typeKey")) for kind in kinds if kind.get("typeKey") and kind.get("typeKey") != GENERIC
    }


async def generic_components(ctx: SkillContext) -> list[dict[str, Any]]:
    return [item for item in await ctx.components() if item.get("kind") == GENERIC]


def build_draft(generic: list[dict[str, Any]], decisions: dict[str, tuple[str | None, float, str]]) -> Draft:
    """``decisions``: handle → (typeKey or None, confidence, reason)."""
    ops: list[dict[str, Any]] = []
    notes: list[str] = []
    op_notes: dict[int, str] = {}
    advice: list[str] = []
    classified: list[dict[str, Any]] = []
    for item in generic:
        handle = item["handle"]
        type_key, confidence, reason = decisions.get(handle, (None, 0.0, "no matching catalog kind"))
        classified.append(
            {"handle": handle, "typeKey": type_key, "confidence": round(confidence, 2), "reason": reason}
        )
        if type_key is None or confidence < MIN_CONFIDENCE:
            advice.append(
                f"`{handle}` ({item.get('terraformType') or 'unknown type'}) stays generic: {reason}"
            )
            continue
        note = f"`{handle}`: classify as `{type_key}` ({confidence:.0%}, {reason})"
        op_notes[len(ops)] = note
        ops.append(retype_op(str(item["id"]), type_key))
        notes.append(note)
    return Draft(
        AGENT,
        ops=ops,
        notes=notes,
        op_notes=op_notes,
        advice=advice,
        data={"generic": len(generic), "classified": classified},
    )


async def classify(ctx: SkillContext) -> Draft:
    generic = await generic_components(ctx)
    await ctx.step("plan", AGENT, generic=len(generic))
    if not generic:
        return Draft(AGENT, advice=["No generic components: every imported resource has a catalog kind."])
    keys = await catalog_keys(ctx)
    decisions: dict[str, tuple[str | None, float, str]] = {
        item["handle"]: (str(item["terraformType"]), EXACT_CONFIDENCE, "its Terraform type is a catalog kind")
        for item in generic
        if item.get("terraformType") in keys
    }
    draft = build_draft(generic, decisions)
    await ctx.step("propose", AGENT, classified=len(draft.ops))
    return draft


__all__ = [
    "AGENT",
    "MIN_CONFIDENCE",
    "build_draft",
    "catalog_keys",
    "classify",
    "generic_components",
    "retype_op",
]
