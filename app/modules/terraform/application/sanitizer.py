"""Redact secrets and account ids from a Terraform plan document before anything is stored.

Pure: the caller's mapping is never mutated; a deep copy comes back with values replaced. Three
signals are combined because none is sufficient on its own (verified against a real ``plan.json``):

1. **``after_sensitive`` / ``before_sensitive``** — the boolean tree Terraform emits next to each
   value. It flags provider-declared sensitive attributes (``aws_db_instance.password``) but *not*
   e.g. Lambda environment variables, so it cannot be the only rule. (There is no
   ``sensitive_values`` key in the plan format.)
2. **Key names** — ``password``/``secret``/``token``/``api_key``/``access_key``/``credential``/
   ``private_key``. Only string values are replaced: a boolean such as
   ``skip_credentials_validation = true`` is harmless and must survive.
3. **ARN account ids** — a 12-digit account id in an ARN is replaced with a stable placeholder, not
   with ``***``: the value stays a valid ARN (references in the graph keep working).

Redacted values become ``***`` and their attribute paths are recorded so the importer can drop them
and the exporter can declare a variable instead of inventing a value.
"""

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.modules.terraform.application.dto import Redaction, SanitizedPlan

SENTINEL = "***"
ACCOUNT_PLACEHOLDER = "000000000000"

_SECRET_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|api[_-]?key|access[_-]?key|credential|private[_-]?key)",
    re.IGNORECASE,
)

#: Account-id field of an ARN: ``arn:aws:…:me-central-1:123456789012:…``.
_ARN_ACCOUNT = re.compile(r"(arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:)(\d{12})(?=:)")

#: Patterns that must never survive sanitization (a leaked credential, not a user value).
_LEAKS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_access_key_id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)

#: Keys whose *sub*tree is a Terraform boolean mirror rather than a value: never redacted.
_SENSITIVITY_KEYS = frozenset({"after_sensitive", "before_sensitive"})


@dataclass
class _Out:
    redactions: list[Redaction] = field(default_factory=list)
    redacted: dict[str, set[str]] = field(default_factory=dict)

    def secret(self, address: str | None, path: tuple[str, ...], *, record: bool = True) -> None:
        dotted = ".".join(path)
        if record:
            self.redactions.append(Redaction(kind="secret", address=address, path=dotted))
        if address and record:
            self.redacted.setdefault(address, set()).add(dotted)

    def account(self, address: str | None, path: tuple[str, ...], *, record: bool = True) -> None:
        if record:
            self.redactions.append(Redaction(kind="account_id", address=address, path=".".join(path)))


def sanitize_plan(plan: Mapping[str, Any]) -> SanitizedPlan:
    """Return a sanitized deep copy plus the redaction report (never the secret values)."""
    document = copy.deepcopy(dict(plan))
    out = _Out()

    changes = document.get("resource_changes")
    if isinstance(changes, list):
        for change in changes:
            if not isinstance(change, dict):
                continue
            address = change.get("address")
            body = change.get("change")
            if not isinstance(address, str) or not isinstance(body, dict):
                continue
            for side in ("after", "before"):
                value = body.get(side)
                if not isinstance(value, dict):
                    continue
                flags = body.get(f"{side}_sensitive")
                _walk(
                    value,
                    flags if isinstance(flags, dict | list) else None,
                    (),
                    address,
                    out,
                )

    # `planned_values`/`prior_state` mirror `after`/`before`: they must be scrubbed (the artifact is
    # stored whole) but their hits are not counted twice. The configuration and the variable values
    # are separate inputs the plan carries, so they are scrubbed and counted.
    for section in ("planned_values", "prior_state", "resource_drift"):
        node = document.get(section)
        if node is not None:
            _walk(node, None, (), None, out, record=False)
    for section in ("configuration", "variables"):
        node = document.get(section)
        if node is not None:
            _walk(node, None, (), None, out)

    return SanitizedPlan(
        document=document,
        redactions=tuple(out.redactions),
        redacted={address: tuple(sorted(paths)) for address, paths in out.redacted.items()},
        leak=_leak(document),
    )


def _walk(
    node: Any,
    flags: Any,
    path: tuple[str, ...],
    address: str | None,
    out: _Out,
    *,
    record: bool = True,
) -> Any:
    """Scrub one node in place and return its replacement (strings change value)."""
    if flags is True:
        _replace_scalars(node, path, address, out, record=record)
        return node
    if isinstance(node, dict):
        for key, value in list(node.items()):
            child_flags = flags.get(key) if isinstance(flags, dict) else None
            if _SECRET_KEY.search(str(key)):
                redacted = _redactable_value(value)
                if redacted is not None:
                    node[key] = redacted
                    out.secret(address, (*path, str(key)), record=record)
                    continue
            node[key] = _walk(value, child_flags, (*path, str(key)), address, out, record=record)
        return node
    if isinstance(node, list):
        for index, item in enumerate(node):
            child_flags = flags[index] if isinstance(flags, list) and index < len(flags) else None
            # Block lists are flattened in the attribute path: `vpc_config.subnet_ids`, not
            # `vpc_config.0.subnet_ids`.
            node[index] = _walk(item, child_flags, path, address, out, record=record)
        return node
    if isinstance(node, str):
        cleaned, replaced = _scrub_account(node)
        if replaced:
            out.account(address, path, record=record)
            return cleaned
    return node


def _replace_scalars(
    node: Any, path: tuple[str, ...], address: str | None, out: _Out, *, record: bool = True
) -> None:
    """A sensitive flag covers the whole subtree (Terraform flags blocks and maps the same way)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, dict | list):
                _replace_scalars(value, (*path, str(key)), address, out, record=record)
            elif value is not None:
                node[key] = SENTINEL
                out.secret(address, (*path, str(key)), record=record)
    elif isinstance(node, list):
        for item in node:
            _replace_scalars(item, path, address, out, record=record)
    elif isinstance(node, str) and node:
        out.secret(address, path, record=record)


def _redactable_value(value: Any) -> str | None:
    """The replacement for a secret-ish key, or ``None`` when the value is a harmless flag.

    Terraform configuration expressions wrap constants as ``{"constant_value": ...}``: a boolean
    flag (``skip_credentials_validation``) must survive, a string (``secret_key``) must not.
    """
    if isinstance(value, str):
        return SENTINEL if value else None
    if isinstance(value, dict) and set(value) == {"constant_value"}:
        inner = value["constant_value"]
        if isinstance(inner, str) and inner:
            return SENTINEL
        return None
    if isinstance(value, (dict, list)):
        return SENTINEL
    return None


def _scrub_account(value: str) -> tuple[str, bool]:
    replaced = False

    def _sub(match: re.Match[str]) -> str:
        nonlocal replaced
        replaced = True
        return f"{match.group(1)}{ACCOUNT_PLACEHOLDER}"

    return _ARN_ACCOUNT.sub(_sub, value), replaced


def _leak(document: Mapping[str, Any]) -> str | None:
    """A credential pattern that survived every rule: the job is quarantined instead of stored."""
    rendered = str(document)
    for name, pattern in _LEAKS:
        if pattern.search(rendered):
            return name
    return None


__all__ = [
    "ACCOUNT_PLACEHOLDER",
    "SENTINEL",
    "sanitize_plan",
]
