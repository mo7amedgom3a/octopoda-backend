"""The repository analyst (A9): explore a checkout, run a credential-free plan, fix what blocks it.

Two personas, one bounded loop:

```
analyst  → ls / rg / read → tofu init, validate, plan        (the phase ends with the plan result)
   │ plan ok  → clean
   └ plan fails → fixer  → read, write, tofu validate/plan     (≤ max_fixes rounds)
                     └ plan ok → fixed (the corrected files go back to the sync)
                     └ still failing → failed (the sync reports the diagnostics)
```

Everything runs through the ``RepoWorkspace`` port (evidence owns the sandbox: argv allowlist, no
shell, writes only to Terraform inputs under the watched folders). Without a model the loop degrades
to a single plan run: ``clean``/``failed`` and no edits — a sync still finishes.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.modules.agents.ports.inbound import (
    RepoAgentOutcome,
    RepoAgentRequest,
    RepoAgentStep,
    RepoFileChange,
)
from app.modules.agents.ports.outbound import (
    RepoCommandOutcome,
    RepoThinker,
    RepoThinkers,
    RepoWorkspace,
    RepoWorkspaceRequest,
    RepoWorkspaces,
)

log = get_logger(__name__)
PROMPT_DIR = Path(__file__).parent / "prompts"

AGENT = "repo"
READ_LIMIT = 4
READ_BYTES = 20_000
OUTPUT_LIMIT = 8_000
PLAN_ARGV = ("tofu", "plan", "-refresh=false", "-lock=false", "-input=false", "-no-color", "-out=tfplan")
INIT_ARGV = ("tofu", "init", "-backend=false", "-input=false", "-no-color")
VALIDATE_ARGV = ("tofu", "validate", "-no-color")


class RepoAction(BaseModel):
    """One turn of an analyst or fixer persona."""

    action: Literal["ls", "rg", "read", "tofu", "write", "finish"]
    path: str | None = None
    paths: list[str] = Field(default_factory=list, max_length=READ_LIMIT)
    pattern: str | None = Field(default=None, max_length=200)
    glob: str | None = Field(default=None, max_length=100)
    args: list[str] = Field(default_factory=list, max_length=10)
    write: dict[str, str] = Field(default_factory=dict)
    summary: str = Field(default="", max_length=2000)


@dataclass(slots=True)
class _Phase:
    files: dict[str, str]
    plan_ok: bool = False
    plan_error: str | None = None
    ran_plan: bool = False
    wrote: bool = False


class RepoAnalyst:
    def __init__(self, *, thinkers: RepoThinkers, workspaces: RepoWorkspaces) -> None:
        self._thinkers = thinkers
        self._workspaces = workspaces

    async def run(self, request: RepoAgentRequest) -> RepoAgentOutcome:
        if not request.files:
            return RepoAgentOutcome(status="skipped", error={"message": "the checkout is empty"})
        thinker = self._thinkers.for_run(budget_tokens=request.budget_tokens)
        workspace = await self._workspaces.open(
            RepoWorkspaceRequest(
                org_id=request.org_id,
                project_id=request.project_id,
                architecture_id=request.architecture_id,
                run_id=uuid4(),
                files=dict(request.files),
                root_path=request.roots[0] if request.roots else ".",
                roots=request.roots,
            )
        )
        try:
            return await self._loop(request, thinker, workspace)
        except Exception as exc:  # noqa: BLE001 - the sync reports the failure, never crashes
            log.warning("agents.repo_analyst.failed", error=type(exc).__name__)
            return RepoAgentOutcome(
                status="failed",
                steps=(RepoAgentStep(agent="analyst", action="error", detail=str(exc)[:300], ok=False),),
                error={"message": f"{type(exc).__name__}: {exc}"[:500]},
            )
        finally:
            await workspace.close()

    # -- the loop ---------------------------------------------------------------------------------

    async def _loop(
        self, request: RepoAgentRequest, thinker: RepoThinker, workspace: RepoWorkspace
    ) -> RepoAgentOutcome:
        steps: list[RepoAgentStep] = []
        files = dict(request.files)
        if not thinker.available():
            plan = await self._run_plan(workspace, files, steps)
            return self._outcome(plan, files, request, steps, summary="No model configured: plan only.")

        analyst = await self._phase(
            request,
            thinker,
            workspace,
            persona="analyst",
            files=files,
            steps=steps,
            plan_error=request.prior_error,
        )
        files = analyst.files
        if analyst.plan_ok:
            return self._outcome(analyst, files, request, steps, summary="The repository already plans.")
        error = analyst.plan_error or request.prior_error
        for round_number in range(1, request.max_fixes + 1):
            fixed = await self._phase(
                request,
                thinker,
                workspace,
                persona="fixer",
                files=files,
                steps=steps,
                plan_error=error,
                round_number=round_number,
            )
            files = fixed.files
            if fixed.plan_ok:
                return self._outcome(
                    fixed, files, request, steps, summary=f"Fixed in {round_number} round(s)."
                )
            error = fixed.plan_error or error
        failed = _Phase(files=files, plan_error=error)
        return self._outcome(failed, files, request, steps, summary="The plan still fails.")

    async def _phase(
        self,
        request: RepoAgentRequest,
        thinker: RepoThinker,
        workspace: RepoWorkspace,
        *,
        persona: str,
        files: dict[str, str],
        steps: list[RepoAgentStep],
        plan_error: str | None = None,
        round_number: int = 0,
    ) -> _Phase:
        phase = _Phase(files=dict(files))
        for index in range(request.max_steps):
            reply = await thinker.structured(
                RepoAction,
                node=persona,
                system=_prompt(f"repo_{persona}"),
                user=self._prompt(
                    request,
                    persona=persona,
                    phase=phase,
                    plan_error=plan_error,
                    index=index,
                    round_number=round_number,
                ),
            )
            if not isinstance(reply, RepoAction):
                break
            action = reply
            if action.action == "finish":
                steps.append(RepoAgentStep(agent=persona, action="finish", detail=action.summary[:500]))
                break
            if action.action == "write":
                await self._write(action, workspace, phase, steps, persona)
                continue
            result = await self._act(action, workspace, phase, request)
            steps.append(_step(persona, action, result))
            if action.action == "tofu" and _is_plan(action.args):
                phase.ran_plan = True
                if result.exit_code == 0:
                    phase.plan_ok = True
                    break
                phase.plan_error = _tail(result.stderr or result.stdout)
                break
        if not phase.ran_plan:
            await self._run_plan(workspace, phase.files, steps, phase=phase)
        return phase

    async def _run_plan(
        self,
        workspace: RepoWorkspace,
        files: dict[str, str],
        steps: list[RepoAgentStep],
        *,
        phase: _Phase | None = None,
    ) -> _Phase:
        """The deterministic safety net: one init + plan on the current file set."""
        target = phase or _Phase(files=dict(files))
        init = await workspace.run(INIT_ARGV, cwd="", timeout_seconds=180)
        steps.append(
            RepoAgentStep(
                agent="sandbox", action="tofu init", detail=_tail(init.stderr)[:400], ok=init.exit_code == 0
            )
        )
        plan = await workspace.run(PLAN_ARGV, cwd="", timeout_seconds=180)
        target.ran_plan = True
        target.plan_ok = plan.exit_code == 0
        target.plan_error = None if target.plan_ok else _tail(plan.stderr or plan.stdout)
        steps.append(
            RepoAgentStep(
                agent="sandbox",
                action="tofu plan",
                detail=_tail(plan.stdout if target.plan_ok else (target.plan_error or ""))[:400],
                ok=target.plan_ok,
            )
        )
        return target

    async def _act(
        self,
        action: RepoAction,
        workspace: RepoWorkspace,
        phase: _Phase,
        request: RepoAgentRequest,
    ) -> RepoCommandOutcome:
        if action.action == "ls":
            return await workspace.run(("ls", "-la", action.path or "."), timeout_seconds=30)
        if action.action == "rg":
            if not action.pattern:
                return _error("rg needs a pattern")
            argv = ["rg", "-n", "--no-heading", "--max-count", "200"]
            if action.glob:
                argv += ["-g", action.glob]
            argv += [action.pattern, action.path or "."]
            return await workspace.run(tuple(argv), timeout_seconds=60)
        if action.action == "read":
            found = await workspace.read(action.paths or ([action.path] if action.path else []))
            return RepoCommandOutcome(exit_code=0, stdout=_render_files(found), stderr="")
        if action.action == "tofu":
            return await workspace.run(_tofu_argv(action.args), timeout_seconds=180)
        return _error(f"unsupported action {action.action!r}")

    async def _write(
        self,
        action: RepoAction,
        workspace: RepoWorkspace,
        phase: _Phase,
        steps: list[RepoAgentStep],
        persona: str,
    ) -> None:
        if not action.write:
            steps.append(RepoAgentStep(agent=persona, action="write", detail="no files", ok=False))
            return
        try:
            await workspace.write(action.write)
        except ValueError as exc:  # the sandbox policy refused the path or size
            steps.append(RepoAgentStep(agent=persona, action="write", detail=str(exc)[:300], ok=False))
            return
        phase.files.update(action.write)
        phase.wrote = True
        steps.append(
            RepoAgentStep(agent=persona, action="write", detail=", ".join(sorted(action.write))[:300])
        )

    # -- prompts and outcome ----------------------------------------------------------------------

    def _prompt(
        self,
        request: RepoAgentRequest,
        *,
        persona: str,
        phase: _Phase,
        plan_error: str | None,
        index: int,
        round_number: int,
    ) -> str:
        parts = [
            f"Repository: {request.repository} @ {request.ref or request.branch}",
            f"Terraform root: {request.roots[0] if request.roots else '.'}"
            + (f" · watched folders: {', '.join(request.roots)}" if len(request.roots) > 1 else ""),
            f"Turn {index + 1} of {request.max_steps}"
            + (f" · fix round {round_number}" if round_number else ""),
            "",
            "Files (paths only; read the ones that matter):",
            _tree(request, limit=400),
        ]
        if persona == "fixer" and plan_error:
            parts += ["", "The plan failed with:", f"<tool_output>\n{plan_error[:4000]}\n</tool_output>"]
        if phase.plan_error:
            parts += [
                "",
                "The last plan attempt failed with:",
                f"<tool_output>\n{phase.plan_error[:4000]}\n</tool_output>",
            ]
        if phase.wrote:
            parts += ["", "You already changed: " + ", ".join(sorted(phase.files))[:500]]
        parts += ["", "Reply with one JSON action object."]
        return "\n".join(parts)

    def _outcome(
        self,
        phase: _Phase,
        files: dict[str, str],
        request: RepoAgentRequest,
        steps: list[RepoAgentStep],
        *,
        summary: str,
    ) -> RepoAgentOutcome:
        corrected = phase.plan_ok and phase.wrote
        status = "fixed" if corrected else ("clean" if phase.plan_ok else "failed")
        return RepoAgentOutcome(
            status=status,
            files=files if corrected else None,
            changes=tuple(_changes(request.files, files)) if corrected else (),
            steps=tuple(steps),
            summary=summary,
            error=None if phase.plan_ok else {"message": (phase.plan_error or "")[:1000]},
        )


def _prompt(name: str) -> str:
    """A9's own prompts (versioned with this loop, not with the chat graph)."""
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def _tofu_argv(args: list[str]) -> tuple[str, ...]:
    values = [item for item in args if item]
    if not values:
        return ("tofu", "version")
    return ("tofu", *values)


def _is_plan(args: list[str]) -> bool:
    return bool(args) and args[0] == "plan"


def _step(persona: str, action: RepoAction, result: RepoCommandOutcome) -> RepoAgentStep:
    detail = (result.stdout or result.stderr or "").strip()
    if action.action == "rg":
        detail = _tail(detail, 1500)
    return RepoAgentStep(
        agent=persona,
        action=" ".join(filter(None, [action.action, action.path or action.pattern or ""]))[:200],
        detail=detail[:1500],
        ok=result.exit_code == 0,
    )


def _error(message: str) -> RepoCommandOutcome:
    return RepoCommandOutcome(exit_code=2, stdout="", stderr=message)


def _tail(text: str, limit: int = OUTPUT_LIMIT) -> str:
    value = (text or "").strip()
    return value[-limit:]


def _render_files(found: dict[str, str]) -> str:
    if not found:
        return "no such file in the checkout"
    return "\n\n".join(f"--- {path} ---\n{content[:READ_BYTES]}" for path, content in sorted(found.items()))


def _tree(request: RepoAgentRequest, *, limit: int) -> str:
    tree = [posixpath.normpath(path) for path in request.tree if path] if request.tree else []
    if not tree:
        tree = sorted(request.files)
    if len(tree) > limit:
        shown = tree[:limit]
        return "\n".join(shown) + f"\n… {len(tree) - limit} more paths"
    return "\n".join(tree)


def _changes(before: dict[str, str], after: dict[str, str]) -> list[RepoFileChange]:
    changes: list[RepoFileChange] = []
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        added = removed = 0
        for line in _diff(old, new):
            if line.startswith("-") and not line.startswith("---"):
                removed += 1
            elif line.startswith("+") and not line.startswith("+++"):
                added += 1
        changes.append(
            RepoFileChange(
                path=path,
                status="added" if old is None else "removed" if new is None else "modified",
                added=added,
                removed=removed,
            )
        )
    return changes


def _diff(old: str | None, new: str | None) -> list[str]:
    import difflib  # noqa: PLC0415 - only needed when there are changes

    return list(difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), lineterm="", n=0))


__all__ = ["AGENT", "RepoAction", "RepoAnalyst"]
