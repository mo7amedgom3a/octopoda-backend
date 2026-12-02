"""Versioned system prompts of the LangGraph agents (Markdown files next to this module).

``prompt(name)`` returns one file; ``PROMPT_VERSION`` is a short hash of all of them, stored on
each run's report so a regression can be traced to a prompt change.
"""

from __future__ import annotations

import hashlib
from functools import cache
from pathlib import Path

_DIR = Path(__file__).parent


@cache
def prompt(name: str) -> str:
    return (_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def _version() -> str:
    digest = hashlib.sha256()
    for path in sorted(_DIR.glob("*.md")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


PROMPT_VERSION = _version()

__all__ = ["PROMPT_VERSION", "prompt"]
