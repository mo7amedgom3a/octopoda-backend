"""Reading a GitHub tarball into a bounded, safe repository snapshot."""

from __future__ import annotations

import io
import tarfile

import pytest

from app.modules.git_integration.infrastructure.github.client import GitHubError
from app.modules.git_integration.infrastructure.github.source import extract_snapshot

TOP = "acme-orders-1f0c2b3d4e5f60718293a4b5c6d7e8f901234567"
SHA = "1f0c2b3d4e5f60718293a4b5c6d7e8f901234567"


def tarball(
    files: dict[str, str | bytes],
    *,
    top: str = TOP,
    links: tuple[tuple[str, str], ...] = (),
    extra_names: tuple[str, ...] = (),
) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            info = tarfile.TarInfo(f"{top}/{path}")
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
        for name, target in links:
            link = tarfile.TarInfo(f"{top}/{name}")
            link.type = tarfile.SYMTYPE
            link.linkname = target
            tar.addfile(link)
        for name in extra_names:
            info = tarfile.TarInfo(name)
            info.size = 0
            tar.addfile(info, io.BytesIO(b""))
    return buffer.getvalue()


def snapshot(archive: bytes, *, root: str = "infra"):
    return extract_snapshot(archive, full_name="acme/orders", ref="", branch="main", root_path=root)


def test_terraform_inputs_are_rerooted_and_text_files_kept_repo_wide() -> None:
    archive = tarball(
        {
            "README.md": "# orders\n",
            "infra/main.tf": 'resource "aws_s3_bucket" "b" {}\n',
            "infra/prod.tfvars": 'region = "us-east-1"\n',
            "infra/modules/net/vpc.tf": 'resource "aws_vpc" "v" {}\n',
            "app/server.py": "print('hi')\n",
            "logo.png": b"\x89PNG\r\n",
            ".terraform/cached.tf": "# provider cache\n",
        }
    )
    found = snapshot(archive)
    assert found.commit_sha == SHA
    assert sorted(found.terraform_files) == ["main.tf", "modules/net/vpc.tf", "prod.tfvars"]
    assert "README.md" in found.files
    assert "app/server.py" in found.files
    assert "logo.png" not in found.files
    assert not any(path.startswith(".terraform/") for path in found.tree)


def test_a_short_ref_is_never_used_as_a_commit_sha() -> None:
    archive = tarball({"infra/main.tf": ""}, top="acme-orders-main")
    found = extract_snapshot(archive, full_name="acme/orders", ref="main", branch="main", root_path="infra")
    assert found.commit_sha == ""


def test_a_full_ref_wins_over_the_archive_name() -> None:
    ref = "abcdefabcdefabcdefabcdefabcdefabcdefabcd"
    archive = tarball({"infra/main.tf": ""})
    found = extract_snapshot(archive, full_name="acme/orders", ref=ref, branch="main", root_path="infra")
    assert found.commit_sha == ref


def test_links_and_escaping_paths_are_skipped() -> None:
    archive = tarball(
        {"infra/main.tf": "", "infra/evil.tf": ""},
        links=(("infra/link.tf", "/etc/passwd"),),
        extra_names=(f"{TOP}/../outside.tf",),
    )
    found = snapshot(archive)
    assert sorted(found.tree) == ["infra/evil.tf", "infra/main.tf"]
    assert sorted(found.skipped) == [f"{TOP}/../outside.tf", f"{TOP}/infra/link.tf"]


def test_large_files_are_skipped_not_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.git_integration.infrastructure.github.source.MAX_FILE_BYTES", 8)
    archive = tarball({"infra/main.tf": "x" * 64})
    found = snapshot(archive)
    assert found.terraform_files == {}
    assert found.skipped == ("infra/main.tf",)


def test_the_file_cap_stops_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.git_integration.infrastructure.github.source.MAX_FILES", 1)
    archive = tarball({"infra/a.tf": "", "infra/b.tf": ""})
    found = snapshot(archive)
    assert sorted(found.files) == ["infra/a.tf"]
    assert "infra/b.tf" in found.skipped


def test_an_unanreadable_archive_is_a_github_error() -> None:
    with pytest.raises(GitHubError):
        snapshot(b"not a tarball")


def test_an_empty_archive_is_a_github_error() -> None:
    with pytest.raises(GitHubError):
        snapshot(tarball({}))


@pytest.mark.parametrize("root", ["../etc", "/etc", "infra/../..", "a\\b"])
def test_an_escaping_root_is_refused(root: str) -> None:
    with pytest.raises(LookupError):
        snapshot(tarball({"infra/main.tf": ""}), root=root)
