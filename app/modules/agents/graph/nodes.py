"""Provider-backed LangGraph nodes. All side effects go through scoped agent tools."""

from __future__ import annotations

import json
import re
from typing import Any

from app.modules.agents.graph.state import AgentState
from app.modules.agents.ports.outbound import AgentTools, RunEmitter

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)
MAX_REPAIRS = 3


def _json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    if match := _FENCE.match(text):
        text = match[1].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end >= start:
        text = text[start : end + 1]
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


async def load_context(state: AgentState, *, tools: AgentTools, emit: RunEmitter) -> AgentState:
    await emit.node("load_context", agent=state["request"]["agent"])
    graph = await tools.call("get_architecture")
    kinds = await tools.call("list_kinds")
    context = {
        "revision": graph.get("revision", 0),
        "components": graph.get("components", [])[:200],
        "connections": graph.get("connections", [])[:200],
        "octo": str(graph.get("octo", ""))[:20_000],
        "kinds": kinds.get("kinds", [])[:150],
    }
    findings = await tools.call("get_findings")
    if "error" not in findings:
        context["findings"] = findings.get("findings", [])[:100]
    estimate = await tools.call("get_estimate")
    if "error" not in estimate:
        context["estimate"] = estimate
    return {**state, "context": context, "repair_attempts": 0}


async def plan(state: AgentState, *, provider: Any, emit: RunEmitter) -> AgentState:
    request: dict[str, Any] = state["request"]
    await emit.node("plan", agent=request["agent"], detail={"boundedContext": True})
    if request["agent"] in {"chat", "reviewer", "security"}:
        plan_steps = ["answer"] if request["agent"] in {"chat", "security"} else ["review"]
    else:
        plan_steps = ["load", "design", "compile", "validate", "review", "propose"]
    prompt = (
        "You are Octopoda's cloud architecture agent. Produce a concise JSON plan only.\n"
        "Never execute infrastructure, never apply Terraform, and never invent credentials.\n"
        f"Agent: {request['agent']}\n"
        f"Request: {request['text']}\n"
        f"Architecture: {request['architecture']}\n"
        f"Scoped context: {json.dumps(state.get('context', {}), separators=(',', ':'))[:30_000]}\n"
        'Return JSON: {"reply":"...","assumptions":[...],"steps":[...]}\n'
    )
    result = await provider(prompt)
    parsed = _json_object(result)
    reply = str(parsed.get("reply", "")).strip()
    return {
        **state,
        "plan": plan_steps,
        "reply": reply,
        "report": {
            "plan": plan_steps,
            "assumptions": parsed.get("assumptions", [])[:20],
        },
    }


async def answer(state: AgentState, *, provider: Any, emit: RunEmitter) -> AgentState:
    request: dict[str, Any] = state["request"]
    await emit.node("answer", agent=request["agent"])
    prompt = (
        "Answer the architecture question from the scoped context below. "
        "Do not claim a change was made. If asked to change infrastructure, say it was not applied "
        "and describe the proposal step.\n"
        f"Request: {request['text']}\n"
        f"Scoped context: {json.dumps(state.get('context', {}), separators=(',', ':'))[:30_000]}\n"
        'Return JSON: {"reply":"...","sources":[{"title":"...","url":"..."}]}\n'
    )
    parsed = _json_object(await provider(prompt))
    reply = str(parsed.get("reply", "")).strip()
    if not reply:
        reply = "I could not derive a grounded answer from the scoped architecture context."
    await emit.token(reply)
    return {**state, "reply": reply, "sources": parsed.get("sources", [])[:20]}


async def propose(state: AgentState, *, provider: Any, emit: RunEmitter) -> AgentState:
    request: dict[str, Any] = state["request"]
    await emit.node("propose", agent=request["agent"])
    prompt = (
        "Design the smallest valid Octopoda .octo patch for the request. "
        "Use only catalog kinds in the context. Preserve existing declarations. "
        "Do not add credentials, account IDs or Terraform apply code. "
        "Return complete JSON, no markdown.\n"
        f"Request: {request['text']}\n"
        f"Architecture name: {request['architecture']}\n"
        f"Scoped context: {json.dumps(state.get('context', {}), separators=(',', ':'))[:30_000]}\n"
        'Return JSON: {"reply":"...","title":"...","rationale":"...","octo":"architecture ...\\n"}\n'
    )
    parsed = _json_object(await provider(prompt))
    text = str(parsed.get("octo", "")).strip()
    if not text:
        text = str(state["context"].get("octo", "")).strip()
    if not text.startswith("architecture "):
        text = f"architecture {request['architecture']}\n{text}"
    reply = str(parsed.get("reply", "")).strip()
    if reply:
        await emit.token(reply)
    return {
        **state,
        "draft_text": text,
        "draft_title": str(parsed.get("title", f"Agent: {request['text'][:170]}"))[:200],
        "draft_rationale": str(parsed.get("rationale", "")),
        "reply": reply,
    }


async def compile_draft(state: AgentState, *, tools: AgentTools, emit: RunEmitter) -> AgentState:
    await emit.node("compile", agent=state["request"]["agent"])
    result = await tools.call("compile_dsl", text=state["draft_text"])
    state = {**state, "ops": list(result.get("ops", [])), "diagnostics": list(result.get("diagnostics", []))}
    if result.get("ok"):
        return state
    if state["repair_attempts"] >= MAX_REPAIRS:
        return state
    await emit.node(
        "repair",
        agent=state["request"]["agent"],
        detail={"diagnostics": state["diagnostics"][:10]},
    )
    return state


async def validate(state: AgentState, *, tools: AgentTools, emit: RunEmitter) -> AgentState:
    await emit.node("validate", agent="reviewer")
    if not state.get("ops"):
        return {
            **state,
            "diagnostics": [{"code": "OCTO_AGENT_NO_CHANGES", "message": "The model produced no change ops"}],
        }
    result = await tools.call("validate_changes", ops=state["ops"])
    issues = list(result.get("issues", []))
    if not result.get("ok"):
        return {**state, "diagnostics": issues}
    await emit.node("handoff", agent="reviewer", detail={"ok": True})
    return {**state, "diagnostics": []}


async def repair(state: AgentState, *, provider: Any, tools: AgentTools, emit: RunEmitter) -> AgentState:
    request = state["request"]
    attempt = state["repair_attempts"] + 1
    await emit.node("repair", agent=request["agent"], detail={"attempt": attempt})
    prompt = (
        "Repair the .octo patch below using only the diagnostics. "
        "Keep existing declarations. Return JSON with the complete corrected .octo text.\n"
        f"DRAFT:\n{state['draft_text']}\n"
        f"DIAGNOSTICS:\n{json.dumps(state['diagnostics'])[:20_000]}\n"
        'Return JSON: {"octo":"architecture ...\\n","reply":"..."}\n'
    )
    parsed = _json_object(await provider(prompt))
    text = str(parsed.get("octo", "")).strip()
    if not text.startswith("architecture "):
        text = state["draft_text"]
    result = await tools.call("compile_dsl", text=text)
    return {
        **state,
        "draft_text": text,
        "ops": list(result.get("ops", [])),
        "diagnostics": list(result.get("diagnostics", [])),
        "repair_attempts": attempt,
    }


async def finalize(state: AgentState, *, tools: AgentTools, emit: RunEmitter) -> AgentState:
    request = state["request"]
    await emit.node("finalize", agent=request["agent"])
    if state.get("diagnostics") or not state.get("ops"):
        return {
            **state,
            "error": {
                "code": "OCTO_AGENT_VALIDATION_FAILED",
                "message": "The generated change could not be validated",
            },
        }
    result = await tools.call(
        "propose_changes",
        title=state["draft_title"],
        rationale=state["draft_rationale"],
        ops=state["ops"],
        baseRevision=state["context"]["revision"],
    )
    if "error" in result:
        return {**state, "error": result["error"]}
    proposal_id = str(result["proposalId"])
    await emit.token("\n\nThe proposal is ready for human approval; no infrastructure was changed.")
    report = {
        "title": state["draft_title"],
        "notes": [state["draft_rationale"]] if state["draft_rationale"] else [],
        "review": {"ok": True},
        "ops": len(state["ops"]),
        "plan": state.get("plan", []),
    }
    state["report"] = report
    state["proposal_id"] = proposal_id
    state["reply"] = (state.get("reply") + "\n\n") if state.get("reply") else ""
    state["reply"] += "Prepared one proposal for review."
    return state
