"""Adapter manifests: loaded from ``manifests/*.yaml``, validated strictly, cached per process.

The YAML files are the allowlist (08 §9): an attempt for a component without a manifest — or with
``enabled: false`` — is rejected. ``tests/unit/test_sync_manifests.py`` asserts every
``SyncComponent`` has exactly one manifest.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml
from pydantic import ConfigDict

from app.modules.sync.domain.value_objects import AdapterManifest, Direction, WriteMode

MANIFEST_DIR = Path(__file__).resolve().parents[1] / "manifests"

_ALLOWED_WRITE_MODES: dict[Direction, set[WriteMode]] = {
    Direction.INBOUND: {WriteMode.PROPOSE, WriteMode.APPEND, WriteMode.DIRECT},
    Direction.OUTBOUND: {WriteMode.RENDER},
    Direction.BIDIRECTIONAL: set(WriteMode),
}


class ManifestFile(AdapterManifest):
    """The on-disk form: unknown keys are a typo, not data."""

    model_config = ConfigDict(extra="forbid")


class ManifestError(ValueError):
    pass


def parse_manifest(text: str, *, source: str = "<manifest>") -> AdapterManifest:
    try:
        raw = yaml.safe_load(text)
        manifest = ManifestFile.model_validate(raw)
    except (yaml.YAMLError, ValueError) as exc:
        raise ManifestError(f"{source}: {exc}") from exc
    if manifest.write_mode not in _ALLOWED_WRITE_MODES[manifest.direction]:
        raise ManifestError(
            f"{source}: writeMode {manifest.write_mode.value} is not allowed for a "
            f"{manifest.direction.value} adapter"
        )
    if manifest.write_mode in (WriteMode.DIRECT, WriteMode.PROPOSE) and not manifest.writable_fields:
        raise ManifestError(f"{source}: writableFields is required for {manifest.write_mode.value}")
    if manifest.expected_interval_seconds is not None and manifest.expected_interval_seconds <= 0:
        raise ManifestError(f"{source}: expectedIntervalSeconds must be positive")
    return AdapterManifest.model_validate(manifest.model_dump(by_alias=True))


@cache
def load_manifests(directory: Path = MANIFEST_DIR) -> dict[str, AdapterManifest]:
    manifests: dict[str, AdapterManifest] = {}
    for path in sorted(directory.glob("*.yaml")):
        manifest = parse_manifest(path.read_text(encoding="utf-8"), source=path.name)
        if path.stem != manifest.component:
            raise ManifestError(f"{path.name}: file name must equal component {manifest.component!r}")
        if manifest.component in manifests:
            raise ManifestError(f"{path.name}: duplicate component {manifest.component!r}")
        manifests[manifest.component] = manifest
    return manifests


__all__ = ["MANIFEST_DIR", "ManifestError", "load_manifests", "parse_manifest"]
