"""Check the ``skills/`` tree: frontmatter, names, size, links, and the vendored files' lock hashes.

    uv run python -m scripts.validate_skills     # exit 1 and list every problem

Rules:
* every ``SKILL.md`` has frontmatter with ``name`` (matching its folder, kebab-case) and a
  ``description`` of at most 1024 characters, and names are unique;
* platform skills stay under 500 lines and every relative Markdown link in them resolves to a
  file (vendored skills' size and links are upstream's choice);
* every vendored file matches the sha256 in ``skills.lock.json``, and nothing is unlisted, so a
  hand edit of upstream text is caught (re-run ``sync_vendor_skills`` instead).
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from app.modules.agents.application.skill_library import (
    DEFAULT_ROOT,
    LOCK_FILE,
    NAME,
    SKILL_FILE,
    SkillError,
    split_frontmatter,
)

MAX_PLATFORM_LINES = 500
MAX_DESCRIPTION = 1024
_LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def _check_skill(skill_md: Path, root: Path, seen: dict[str, Path]) -> list[str]:
    problems: list[str] = []
    where = skill_md.relative_to(root).as_posix()
    text = skill_md.read_text(encoding="utf-8")
    try:
        meta, _ = split_frontmatter(text)
    except SkillError as exc:
        return [f"{where}: {exc}"]
    name = str(meta.get("name") or "")
    if name != skill_md.parent.name or not NAME.match(name):
        problems.append(f"{where}: name {name!r} must be kebab-case and match its folder")
    if name in seen:
        problems.append(f"{where}: duplicate name {name!r} (also {seen[name]})")
    seen[name] = skill_md.parent
    description = str(meta.get("description") or "").strip()
    if not description or len(description) > MAX_DESCRIPTION:
        problems.append(f"{where}: description must be 1-{MAX_DESCRIPTION} characters")
    if not where.startswith("platform/"):
        return problems  # vendored: size and links are upstream's; the lock file guards the text
    if len(text.splitlines()) > MAX_PLATFORM_LINES:
        problems.append(f"{where}: over {MAX_PLATFORM_LINES} lines; move detail into references/")
    for target in _LINK.findall(text):
        if "://" in target or target.startswith("mailto:"):
            continue
        if not (skill_md.parent / target).resolve().is_file():
            problems.append(f"{where}: broken link {target}")
    return problems


def _check_lock(root: Path) -> list[str]:
    lock_path = root / LOCK_FILE
    if not lock_path.is_file():
        return [f"{LOCK_FILE} is missing; run scripts.sync_vendor_skills"]
    expected: dict[str, str] = json.loads(lock_path.read_text(encoding="utf-8")).get("files", {})
    problems: list[str] = []
    actual = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (root / "vendor").rglob("*")
        if path.is_file() and path.name != ".DS_Store"
    }
    for path, digest in sorted(expected.items()):
        if path not in actual:
            problems.append(f"{path}: in {LOCK_FILE} but missing")
        elif actual[path] != digest:
            problems.append(f"{path}: changed since sync (re-run scripts.sync_vendor_skills)")
    problems.extend(f"{path}: not in {LOCK_FILE}" for path in sorted(set(actual) - set(expected)))
    return problems


def validate(root: Path = DEFAULT_ROOT) -> list[str]:
    problems: list[str] = []
    seen: dict[str, Path] = {}
    for skill_md in sorted(root.rglob(SKILL_FILE)):
        problems.extend(_check_skill(skill_md, root, seen))
    if (root / "vendor").is_dir():
        problems.extend(_check_lock(root))
    return problems


def main() -> None:
    problems = validate()
    for problem in problems:
        print(problem)
    if problems:
        sys.exit(1)
    print("skills ok")


if __name__ == "__main__":
    main()
