"""Versioned system prompts of the LangGraph agents (Markdown files next to this module).

``prompt(name)`` returns one file; ``PROMPT_VERSION`` is a short hash of all of them and of the
knowledge skills (``skills/``) the agents load, stored on each run's report so a regression can be
traced to a prompt or skill change.
"""

from __future__ import annotations

import hashlib
from functools import cache
from pathlib import Path

from app.modules.agents.application.skill_library import default_library

_DIR = Path(__file__).parent


@cache
def prompt(name: str) -> str:
    return (_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def _version() -> str:
    digest = hashlib.sha256()
    for path in sorted(_DIR.glob("*.md")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    digest.update(default_library().version().encode())
    return digest.hexdigest()[:12]


PROMPT_VERSION = _version()


@cache
def with_skills(name: str, *sections: tuple[str, str]) -> str:
    """``prompt(name)`` followed by chosen skill sections, for nodes that make one structured call.

    Such a node cannot call ``activate_skill`` mid-answer, so the code picks what it needs:
    each ``(skill, heading)`` adds that ``##`` section (the whole skill when heading is ``""``).
    """
    library = default_library()
    blocks = []
    for skill, heading in sections:
        body = library.section(skill, heading) if heading else str(library.load(skill)["instructions"])
        if body:
            blocks.append(f'<skill name="{skill}">\n{body}\n</skill>')
    return "\n\n".join([prompt(name), *blocks])


__all__ = ["PROMPT_VERSION", "prompt", "with_skills"]
