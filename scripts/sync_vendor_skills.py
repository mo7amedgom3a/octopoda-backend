"""Vendor the Terraform authoring skills from ``hashicorp/agent-skills`` into ``skills/vendor``.

Pinned to one commit so a sync is reproducible and a skill change shows up as a diff. Only the
infrastructure-authoring skills Octopoda's agents use are copied (the provider-development skills
are for Go plugin authors and would only confuse them); a skill whose ``lifecycle-status`` is not
``active`` is skipped. ``skills/skills.lock.json`` records the commit and a sha256 per file, and
``scripts/validate_skills.py`` checks the tree against it.

    uv run python -m scripts.sync_vendor_skills            # sync the pinned commit
    uv run python -m scripts.sync_vendor_skills --ref <sha> # move the pin, then review the diff
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import yaml

REPO_URL = "https://github.com/hashicorp/agent-skills.git"
PINNED_REF = "5e30fa5c867ba6777c37e4206babfd08049c396f"
UPSTREAM = "hashicorp/agent-skills"

#: Infrastructure-authoring skills only. Deferred: terraform-stacks, terraform-search-import.
#: Excluded: azure-verified-modules (the catalog is AWS-only) and every provider-* skill.
ALLOWED_SKILLS = ("refactor-module", "terraform-policy", "terraform-style-guide", "terraform-test")

ROOT = Path(__file__).resolve().parents[1] / "skills"
DEST = ROOT / "vendor" / "hashicorp" / "terraform"
LOCK = ROOT / "skills.lock.json"


def frontmatter(skill_md: Path) -> dict[str, Any]:
    text = skill_md.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return {}
    return yaml.safe_load(text.split("---", 2)[1]) or {}


def file_hashes(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _git(*args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise SystemExit("git is required to sync vendored skills")
    # Fixed argv (no shell); the only variable parts are the temp dir and the pinned ref.
    return subprocess.check_output([git, *args], text=True).strip()  # noqa: S603


def _checkout(ref: str, into: Path) -> str:
    _git("init", "-q", str(into))
    _git("-C", str(into), "fetch", "-q", "--depth", "1", REPO_URL, ref)
    _git("-C", str(into), "checkout", "-q", "FETCH_HEAD")
    return _git("-C", str(into), "rev-parse", "HEAD")


def sync(ref: str = PINNED_REF) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp)
        commit = _checkout(ref, checkout)
        source = checkout / "plugins" / "terraform" / "skills"

        if DEST.exists():
            shutil.rmtree(DEST)
        DEST.mkdir(parents=True)
        shutil.copy2(checkout / "LICENSE", DEST / "LICENSE")

        skills: dict[str, dict[str, Any]] = {}
        for name in ALLOWED_SKILLS:
            skill_md = source / name / "SKILL.md"
            if not skill_md.is_file():
                print(f"skip {name}: not in {UPSTREAM}@{commit[:12]}")
                continue
            meta = frontmatter(skill_md)
            status = (meta.get("metadata") or {}).get("lifecycle-status", "active")
            if status != "active":
                print(f"skip {name}: lifecycle-status={status}")
                continue
            shutil.copytree(
                source / name, DEST / name, ignore=shutil.ignore_patterns(".gitignore", ".DS_Store")
            )
            version = (meta.get("metadata") or {}).get("version")
            skills[name] = {"lifecycle_status": status, "version": version}

    lock = {
        UPSTREAM: {
            "commit": commit,
            "license": "MPL-2.0",
            "path": DEST.relative_to(ROOT).as_posix(),
            "skills": skills,
        },
        "files": file_hashes(DEST),
    }
    LOCK.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"synced {len(skills)} skills from {UPSTREAM}@{commit[:12]}")
    return lock


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ref", default=PINNED_REF, help="commit or tag to vendor")
    sync(parser.parse_args().ref)


if __name__ == "__main__":
    main()
