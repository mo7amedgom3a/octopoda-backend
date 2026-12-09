"""Knowledge skills (``SKILL.md`` folders) the agents load on demand.

Not to be confused with ``application/skills/``, the deterministic Python skills the graph calls.
These are Markdown instructions following the open Agent Skills layout: a folder whose
``SKILL.md`` starts with YAML frontmatter (``name``, ``description``) and may hold
``references/``, ``examples/`` and other files read lazily.

Progressive disclosure: only each skill's name and description are read at startup and shown to
an agent as an index; ``load`` returns the full instructions, ``read_resource`` one supporting
file. Every skill sits under a namespace (its path below the root, such as
``vendor/hashicorp/terraform`` or ``platform``) so each agent sees only the namespaces it is
allowed.

Vendored skills are third-party text: the agent treats them as reference material, and they can
never widen what an agent's tools allow.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml

#: ``octopoda-backend/skills``; the Docker image copies it to ``/app/skills``.
DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "skills"
SKILL_FILE = "SKILL.md"
LOCK_FILE = "skills.lock.json"
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_RESOURCE_BYTES = 200_000


class SkillError(ValueError):
    """A skill or resource that does not exist, is not allowed, or is malformed."""


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    namespace: str
    description: str
    root: Path
    resources: tuple[str, ...]

    @property
    def qualified(self) -> str:
        return f"{self.namespace}/{self.name}"


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """``(frontmatter, body)`` of a ``SKILL.md``; raises ``SkillError`` without frontmatter."""
    if not text.startswith("---"):
        raise SkillError("SKILL.md must start with YAML frontmatter")
    try:
        _, raw, body = text.split("---", 2)
    except ValueError as exc:
        raise SkillError("SKILL.md frontmatter is not closed") from exc
    meta = yaml.safe_load(raw) or {}
    if not isinstance(meta, dict):
        raise SkillError("SKILL.md frontmatter must be a mapping")
    return meta, body.strip()


class SkillLibrary:
    def __init__(self, root: Path = DEFAULT_ROOT) -> None:
        self.root = root.resolve()
        self._skills: dict[str, Skill] = {}
        self.reload()

    def reload(self) -> None:
        skills: dict[str, Skill] = {}
        if self.root.is_dir():
            for skill_md in sorted(self.root.rglob(SKILL_FILE)):
                skill = self._read(skill_md)
                if skill is None:
                    continue
                if skill.name in skills:
                    raise SkillError(f"duplicate skill name {skill.name!r}")
                skills[skill.name] = skill
        self._skills = skills

    def _read(self, skill_md: Path) -> Skill | None:
        directory = skill_md.parent
        meta, _ = split_frontmatter(skill_md.read_text(encoding="utf-8"))
        name = str(meta.get("name") or "")
        if name != directory.name or not NAME.match(name):
            raise SkillError(f"{skill_md}: name {name!r} must match its folder {directory.name!r}")
        if (meta.get("metadata") or {}).get("lifecycle-status", "active") != "active":
            return None
        description = " ".join(str(meta.get("description") or "").split())
        if not description:
            raise SkillError(f"{skill_md}: description is required")
        resources = tuple(
            sorted(
                path.relative_to(directory).as_posix()
                for path in directory.rglob("*")
                if path.is_file() and path.name != SKILL_FILE
            )
        )
        return Skill(
            name=name,
            namespace=directory.parent.relative_to(self.root).as_posix(),
            description=description,
            root=directory,
            resources=resources,
        )

    # --- queries --------------------------------------------------------------------------------

    def skills(self, namespaces: Sequence[str] | None = None) -> list[Skill]:
        return [skill for skill in self._skills.values() if _allowed(skill, namespaces)]

    def get(self, name: str, namespaces: Sequence[str] | None = None) -> Skill:
        skill = self._skills.get(name)
        if skill is None or not _allowed(skill, namespaces):
            raise SkillError(f"unknown skill {name!r}")
        return skill

    def index(self, namespaces: Sequence[str] | None = None) -> str:
        """The ``<available_skills>`` block for a system prompt: one line per skill."""
        lines = [f"- `{skill.name}`: {skill.description}" for skill in self.skills(namespaces)]
        if not lines:
            return ""
        return "\n".join(["<available_skills>", *lines, "</available_skills>"])

    def load(self, name: str, namespaces: Sequence[str] | None = None) -> dict[str, object]:
        skill = self.get(name, namespaces)
        _, body = split_frontmatter((skill.root / SKILL_FILE).read_text(encoding="utf-8"))
        return {"name": skill.name, "instructions": body, "resources": list(skill.resources)}

    def instructions(self, names: Iterable[str], namespaces: Sequence[str] | None = None) -> str:
        """Several skills' instructions as ``<skill name=…>`` blocks, for a prompt that always needs them."""
        blocks = []
        for name in names:
            body = self.load(name, namespaces)["instructions"]
            blocks.append(f'<skill name="{name}">\n{body}\n</skill>')
        return "\n\n".join(blocks)

    def read_resource(self, name: str, path: str, namespaces: Sequence[str] | None = None) -> str:
        skill = self.get(name, namespaces)
        if path not in skill.resources:
            raise SkillError(f"{name} has no resource {path!r}")
        target = (skill.root / path).resolve()
        if not target.is_relative_to(skill.root.resolve()) or not target.is_file():
            raise SkillError(f"{name} has no resource {path!r}")
        data = target.read_bytes()[:MAX_RESOURCE_BYTES]
        return data.decode("utf-8", errors="replace")

    def section(self, name: str, heading: str, namespaces: Sequence[str] | None = None) -> str:
        """One ``##`` section of a skill (case-insensitive heading match), or ``""``."""
        body = str(self.load(name, namespaces)["instructions"])
        wanted = heading.strip().lower()
        out: list[str] = []
        taking = False
        for line in body.splitlines():
            if line.startswith("## "):
                taking = line[3:].strip().lower() == wanted
            if taking:
                out.append(line)
        return "\n".join(out).strip()

    def version(self) -> str:
        """Short hash of every skill file, so a run records the skills it was given."""
        digest = hashlib.sha256()
        if self.root.is_dir():
            for path in sorted(self.root.rglob("*")):
                if path.is_file() and path.name != ".DS_Store":
                    digest.update(path.relative_to(self.root).as_posix().encode())
                    digest.update(path.read_bytes())
        return digest.hexdigest()[:12]


def _allowed(skill: Skill, namespaces: Sequence[str] | None) -> bool:
    if namespaces is None:
        return True
    return any(skill.qualified == ns or skill.qualified.startswith(f"{ns.rstrip('/')}/") for ns in namespaces)


@cache
def default_library() -> SkillLibrary:
    return SkillLibrary()


__all__ = [
    "DEFAULT_ROOT",
    "LOCK_FILE",
    "Skill",
    "SkillError",
    "SkillLibrary",
    "default_library",
    "split_frontmatter",
]
