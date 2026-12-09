"""Knowledge skills: index, progressive loading, namespaces, traversal guard, the repo's tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.modules.agents.application.catalog import AGENT_SPECS
from app.modules.agents.application.skill_library import SkillError, SkillLibrary, default_library
from app.modules.agents.application.tools import TOOL_NAMES
from scripts.validate_skills import validate


def _skill(root: Path, namespace: str, name: str, body: str = "## Rules\nbe good\n", **meta: str) -> Path:
    directory = root / namespace / name
    directory.mkdir(parents=True)
    front = {"name": name, "description": f"{name} does things", **meta}
    lines = ["---", *(f"{k}: {v}" for k, v in front.items()), "---", body]
    (directory / "SKILL.md").write_text("\n".join(lines))
    return directory


def test_index_is_scoped_by_namespace(tmp_path: Path) -> None:
    _skill(tmp_path, "vendor/hashicorp/terraform", "tf-style")
    _skill(tmp_path, "platform", "octo-tf")
    library = SkillLibrary(tmp_path)

    everything = library.index()
    assert "`tf-style`" in everything and "`octo-tf`" in everything
    scoped = library.index(["platform/octo-tf"])
    assert "`octo-tf`" in scoped and "tf-style" not in scoped
    assert library.index(["nothing"]) == ""
    with pytest.raises(SkillError):
        library.load("tf-style", ["platform"])


def test_load_and_read_resource(tmp_path: Path) -> None:
    directory = _skill(tmp_path, "platform", "octo-tf", body="## Rules\nalpha\n\n## Other\nbeta\n")
    (directory / "references").mkdir()
    (directory / "references" / "table.md").write_text("| a |")
    library = SkillLibrary(tmp_path)

    loaded = library.load("octo-tf")
    assert loaded["instructions"].startswith("## Rules")
    assert loaded["resources"] == ["references/table.md"]
    assert library.read_resource("octo-tf", "references/table.md") == "| a |"
    assert library.section("octo-tf", "rules") == "## Rules\nalpha"


@pytest.mark.parametrize("path", ["../../secret.txt", "/etc/passwd", "SKILL.md", "references/missing.md"])
def test_read_resource_refuses_paths_outside_the_list(tmp_path: Path, path: str) -> None:
    _skill(tmp_path, "platform", "octo-tf")
    (tmp_path / "secret.txt").write_text("no")
    with pytest.raises(SkillError):
        SkillLibrary(tmp_path).read_resource("octo-tf", path)


def test_inactive_skills_are_skipped_and_names_must_match(tmp_path: Path) -> None:
    directory = _skill(tmp_path, "vendor", "old-skill")
    text = (
        (directory / "SKILL.md")
        .read_text()
        .replace("---\n## Rules", "metadata:\n  lifecycle-status: retired\n---\n## Rules")
    )
    (directory / "SKILL.md").write_text(text)
    assert SkillLibrary(tmp_path).skills() == []

    bad = tmp_path / "other"
    (bad / "folder").mkdir(parents=True)
    (bad / "folder" / "SKILL.md").write_text("---\nname: different\ndescription: x\n---\nbody")
    with pytest.raises(SkillError):
        SkillLibrary(bad)


def test_repository_skills_tree_is_valid() -> None:
    assert validate() == []
    names = {skill.name for skill in default_library().skills()}
    assert {"terraform-style-guide", "terraform-test", "octo-to-terraform"} <= names


def test_agent_skill_namespaces_resolve_and_tools_exist() -> None:
    library = default_library()
    for spec in AGENT_SPECS:
        for namespace in spec.skills:
            assert library.skills([namespace]), f"{spec.kind}: no skill under {namespace}"
        if spec.skills:
            assert {"activate_skill", "read_skill_resource"} <= set(spec.tools)
    assert {"activate_skill", "read_skill_resource"} <= TOOL_NAMES
