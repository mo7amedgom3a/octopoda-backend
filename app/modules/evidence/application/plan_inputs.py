"""Placeholder inputs for a credential-free plan (shared by draft checks and repository scans).

The root module's required variables (``region``, redacted secrets) get typed placeholders in
``zz_octopoda_plan.auto.tfvars.json`` so ``terraform plan`` can run without the real values.
fmt/validate ignore the file.
"""

from __future__ import annotations

import json
import re
from typing import Any

PLAN_INPUTS_FILE = "zz_octopoda_plan.auto.tfvars.json"
PLAN_REGION = "us-east-1"
_VARIABLE = re.compile(r'^variable "([^"]+)" \{\n(.*?)^\}', re.MULTILINE | re.DOTALL)
_DEFAULT = re.compile(r"^\s*default\s*=", re.MULTILINE)
_TYPE = re.compile(r"^\s*type\s*=\s*([a-z]+)", re.MULTILINE)


def plan_inputs(files: dict[str, str]) -> dict[str, Any]:
    """A placeholder for every root-module variable without a default (by its declared type)."""
    values: dict[str, Any] = {}
    for path, text in files.items():
        if "/" in path or not path.endswith(".tf"):
            continue
        for name, body in _VARIABLE.findall(text):
            if _DEFAULT.search(body):
                continue
            match = _TYPE.search(body)
            kind = match.group(1) if match else "string"
            if kind == "number":
                values[name] = 1
            elif kind == "bool":
                values[name] = False
            elif kind in {"list", "set", "tuple"}:
                values[name] = []
            elif kind in {"map", "object"}:
                values[name] = {}
            else:
                values[name] = PLAN_REGION if name.endswith("region") else "octopoda-plan-placeholder"
    return values


_ASSIGNMENT = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_-]*)\s*=", re.MULTILINE)


def missing_plan_inputs(files: dict[str, str]) -> dict[str, Any]:
    """``plan_inputs`` minus what the root already assigns in ``*.tfvars``/``*.tfvars.json``.

    The placeholder file sorts last (``zz_…auto.tfvars.json``), so it would *override* a
    repository's real values; it may only fill variables nothing else sets."""
    assigned: set[str] = set()
    for path, text in files.items():
        if "/" in path or path == PLAN_INPUTS_FILE:
            continue
        if path.endswith(".tfvars"):
            assigned.update(_ASSIGNMENT.findall(text))
        elif path.endswith(".tfvars.json"):
            try:
                document = json.loads(text)
            except ValueError:
                continue
            if isinstance(document, dict):
                assigned.update(str(key) for key in document)
    return {name: value for name, value in plan_inputs(files).items() if name not in assigned}


__all__ = ["PLAN_INPUTS_FILE", "PLAN_REGION", "missing_plan_inputs", "plan_inputs"]
