"""What a repository-analyst sandbox may run (pure, enforced by the sandbox owner).

A repository is untrusted input. The session therefore runs **argv only** — never a shell — from a
short allowlist, inside the session root, with a per-command timeout. Writers go through the session's
``write`` path (checked again against the watched roots and the allowed file types), so no command can
edit anything by itself.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass

MAX_ARGV = 16
MAX_ARG_LENGTH = 200
DEFAULT_TIMEOUT_SECONDS = 180

#: Binary → the subcommands it may be asked to run. ``None`` means "any arguments" (readers/tools).
ALLOWED: dict[str, frozenset[str] | None] = {
    "tofu": frozenset({"fmt", "init", "validate", "plan", "show", "version", "providers"}),
    "terraform": frozenset({"fmt", "init", "validate", "plan", "show", "version", "providers"}),
    "rg": None,
    "grep": None,
    "ls": None,
    "find": None,
    "cat": None,
    "head": None,
    "tail": None,
    "wc": None,
    "jq": None,
    "tree": None,
    "file": None,
    "env": None,
}
#: A reader may take a path, never another program's flag that writes or evaluates.
FORBIDDEN_ARGS = frozenset({"-exec", "-execdir", "-delete", "-ok", "-i", "--in-place", "-o"})

#: The only files the analyst may write back: Terraform inputs under the bound roots.
WRITABLE_SUFFIXES = (".tf", ".tfvars", ".hcl")
WRITABLE_NAMES = frozenset({"terraform.tfvars"})
FORBIDDEN_DIRS = frozenset({".github", ".git", ".terraform"})
MAX_WRITE_BYTES = 256 * 1024
MAX_WRITE_FILES = 40


class CommandNotAllowedError(ValueError):
    """The command or write is outside the sandbox policy."""


@dataclass(frozen=True, slots=True)
class CheckedCommand:
    argv: tuple[str, ...]
    cwd: str
    timeout_seconds: int


def check_command(
    argv: tuple[str, ...], *, cwd: str = "", timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
) -> CheckedCommand:
    if not argv:
        raise CommandNotAllowedError("empty command")
    if len(argv) > MAX_ARGV:
        raise CommandNotAllowedError(f"at most {MAX_ARGV} arguments")
    if any(len(item) > MAX_ARG_LENGTH for item in argv):
        raise CommandNotAllowedError("an argument is too long")
    binary = argv[0]
    allowed = ALLOWED.get(binary)
    if allowed is None and binary not in ALLOWED:
        raise CommandNotAllowedError(f"{binary!r} is not allowed in a repository sandbox")
    if allowed is not None:
        subcommand = argv[1] if len(argv) > 1 else ""
        if subcommand not in allowed:
            raise CommandNotAllowedError(f"{binary} {subcommand!r} is not allowed")
    for argument in argv[1:]:
        if argument in FORBIDDEN_ARGS:
            raise CommandNotAllowedError(f"{argument!r} is not allowed")
        if argument.startswith("--upload") or argument.startswith("--exec"):
            raise CommandNotAllowedError(f"{argument!r} is not allowed")
    cleaned = _clean_cwd(cwd)
    return CheckedCommand(
        argv=tuple(argv),
        cwd=cleaned,
        timeout_seconds=max(1, min(timeout_seconds, DEFAULT_TIMEOUT_SECONDS)),
    )


def _clean_cwd(cwd: str) -> str:
    value = (cwd or ".").strip().strip("/")
    if not value or value == ".":
        return ""
    if value.startswith("..") or "/../" in f"/{value}/" or "\\" in value:
        raise CommandNotAllowedError("cwd must stay inside the repository")
    return posixpath.normpath(value)


def check_write(path: str, content: str, *, roots: tuple[str, ...]) -> str:
    """Return the cleaned, repo-relative path of a file the analyst may write."""
    candidate = (path or "").strip().lstrip("/")
    if not candidate or candidate.startswith("..") or "/../" in f"/{candidate}/" or "\\" in candidate:
        raise CommandNotAllowedError(f"unsafe path {path!r}")
    cleaned = posixpath.normpath(candidate)
    parts = cleaned.split("/")
    if any(part in FORBIDDEN_DIRS for part in parts) or any(part.startswith(".") for part in parts):
        raise CommandNotAllowedError(f"{path!r} is not a Terraform input")
    name = parts[-1]
    if not (name.endswith(WRITABLE_SUFFIXES) or name in WRITABLE_NAMES):
        raise CommandNotAllowedError(f"{path!r} is not a Terraform input")
    watched = [root for root in roots if root not in {"", "."}]
    if watched and not any(cleaned == root or cleaned.startswith(f"{root}/") for root in watched):
        raise CommandNotAllowedError(f"{path!r} is outside the watched folders")
    if len(content.encode("utf-8")) > MAX_WRITE_BYTES:
        raise CommandNotAllowedError(f"{path!r} is too large to write")
    return cleaned


__all__ = [
    "ALLOWED",
    "DEFAULT_TIMEOUT_SECONDS",
    "FORBIDDEN_ARGS",
    "MAX_WRITE_BYTES",
    "MAX_WRITE_FILES",
    "WRITABLE_SUFFIXES",
    "CheckedCommand",
    "CommandNotAllowedError",
    "check_command",
    "check_write",
]
