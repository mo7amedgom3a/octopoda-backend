"""Catalog icons: parse the official AWS Architecture Icons package into catalog entries.

Pure domain code (no I/O). Given a path inside the package, ``parse_aws_icon_path`` returns the
logical icon (stable key, set, category, display name) and the file variant (size, theme).

Package layout (release 07312026):

- service  ``Architecture-Service-Icons_<rel>/Arch_<Category>/<size>/Arch_<Name>[_Light|_Dark]_<size>.svg``
- resource ``Resource-Icons_<rel>/Res_<Category>/Res_<Service>_<Resource>_48[_Light|_Dark].svg``
- group    ``Architecture-Group-Icons_<rel>/<Name>_32[_Dark].svg``  (VPC, subnets, region, account…)
- category ``Category-Icons_<rel>/Arch-Category_<size>/Arch-Category_<Name>_<size>.svg``

Keys look like ``aws/service/compute/amazon-ec2``, ``aws/resource/aws-lambda/lambda-function``,
``aws/group/virtual-private-cloud-vpc`` and ``aws/category/compute``. They are stable across
package releases, so ``catalog.services.icon_key`` / ``ui_hints.icon`` can reference them.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import PurePosixPath

# Deterministic ids: the same icon key gets the same id in every environment and re-sync.
ICON_NAMESPACE = uuid.UUID("6f0c1a52-3c1e-4f0b-9d3b-0c7a1e5d2b10")


class IconSet(StrEnum):
    SERVICE = "service"
    RESOURCE = "resource"
    GROUP = "group"
    CATEGORY = "category"


class IconTheme(StrEnum):
    DEFAULT = "default"
    LIGHT = "light"
    DARK = "dark"


_SERVICE_PATH_PARTS = 4  # root / Arch_<Category> / <size> / file
_GROUP_PATH_PARTS = 2  # root / file


class IconParseError(ValueError):
    """The path is not an icon from the AWS package (or uses an unknown layout)."""


@dataclass(frozen=True, slots=True)
class ParsedIcon:
    provider_id: str
    icon_set: IconSet
    key: str  # aws/service/amazon-ec2
    slug: str  # amazon-ec2
    name: str  # Amazon EC2
    service_name: str | None  # for resources: 'AWS Lambda'
    category: str | None  # 'compute'
    category_name: str | None  # 'Compute'
    source_prefix: str  # AWS naming prefix: 'Arch' | 'Res' | 'Arch-Category' | 'Group'
    size: int
    theme: IconTheme
    release: date  # package release, e.g. 2026-07-31
    source_path: str

    @property
    def icon_id(self) -> uuid.UUID:
        return icon_id_for(self.key)

    @property
    def variant_id(self) -> uuid.UUID:
        return uuid.uuid5(self.icon_id, f"{self.size}-{self.theme.value}")

    @property
    def storage_prefix(self) -> str:
        """R2 key prefix for every variant of this icon (immutable per release)."""
        return f"icons/{self.provider_id}/{self.release.isoformat()}/{self.key.split('/', 1)[1]}/"

    @property
    def object_key(self) -> str:
        suffix = "" if self.theme is IconTheme.DEFAULT else f"-{self.theme.value}"
        return f"{self.storage_prefix}{self.size}{suffix}.svg"


def icon_id_for(key: str) -> uuid.UUID:
    return uuid.uuid5(ICON_NAMESPACE, key)


def slugify(text: str) -> str:
    text = text.strip().lower().replace("&", "and")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def humanize(text: str) -> str:
    """'AWS-Elemental-Appliances-&-Software' → 'AWS Elemental Appliances & Software'."""
    return re.sub(r"\s+", " ", text.replace("-", " ")).strip()


_RELEASE = re.compile(r"_(\d{2})(\d{2})(\d{4})$")  # MMDDYYYY suffix on package folders
_SERVICE = re.compile(r"^Arch_(?P<name>.+?)(?:_(?P<theme>Light|Dark))?_(?P<size>\d+)\.svg$")
_RESOURCE = re.compile(r"^Res_(?P<name>.+?)\s*_(?P<size>\d+)(?:_(?P<theme>Light|Dark))?\.svg$")
_GROUP = re.compile(r"^(?P<name>.+?)_(?P<size>\d+)(?:_(?P<theme>Light|Dark))?\.svg$")
_CATEGORY = re.compile(r"^Arch-Category_(?P<name>.+?)_(?P<size>\d+)\.svg$")


def _release(folder: str) -> date:
    m = _RELEASE.search(folder)
    if not m:
        raise IconParseError(f"package folder without release date: {folder}")
    month, day, year = (int(g) for g in m.groups())
    return date(year, month, day)


def _theme(value: str | None) -> IconTheme:
    return IconTheme(value.lower()) if value else IconTheme.DEFAULT


def _category(folder: str, prefix: str) -> tuple[str, str]:
    raw = folder.removeprefix(prefix)
    return slugify(raw), humanize(raw)


def parse_aws_icon_path(path: str | PurePosixPath) -> ParsedIcon:
    """Parse a path relative to the package root (e.g. 'Resource-Icons_07312026/Res_Compute/…')."""
    p = PurePosixPath(path)
    if p.suffix.lower() != ".svg" or len(p.parts) < _GROUP_PATH_PARTS:
        raise IconParseError(f"not an svg icon path: {path}")
    root, filename = p.parts[0], p.name
    release = _release(root)

    if root.startswith("Architecture-Service-Icons_"):
        m = _SERVICE.match(filename)
        if not m or len(p.parts) != _SERVICE_PATH_PARTS:
            raise IconParseError(f"unexpected service icon path: {path}")
        category, category_name = _category(p.parts[1], "Arch_")
        name = m["name"]
        return ParsedIcon(
            provider_id="aws",
            icon_set=IconSet.SERVICE,
            # AWS colors service icons by category and lists a few services under two
            # categories with different artwork, so the category is part of the key.
            key=f"aws/service/{category}/{slugify(name)}",
            slug=slugify(name),
            name=humanize(name),
            service_name=None,
            category=category,
            category_name=category_name,
            source_prefix="Arch",
            size=int(m["size"]),
            theme=_theme(m["theme"]),
            release=release,
            source_path=str(p),
        )

    if root.startswith("Resource-Icons_"):
        m = _RESOURCE.match(filename)
        if not m:
            raise IconParseError(f"unexpected resource icon path: {path}")
        category, category_name = _category(p.parts[1], "Res_")
        raw = m["name"]
        service_raw, _, resource_raw = raw.partition("_")
        if resource_raw:
            slug = f"{slugify(service_raw)}/{slugify(resource_raw)}"
            name, service_name = humanize(resource_raw), humanize(service_raw)
        else:  # general icons: 'Res_Data-Table_48_Dark.svg'
            slug, name, service_name = slugify(raw), humanize(raw), None
        return ParsedIcon(
            provider_id="aws",
            icon_set=IconSet.RESOURCE,
            key=f"aws/resource/{slug}",
            slug=slug,
            name=name,
            service_name=service_name,
            category=category,
            category_name=category_name,
            source_prefix="Res",
            size=int(m["size"]),
            theme=_theme(m["theme"]),
            release=release,
            source_path=str(p),
        )

    if root.startswith("Architecture-Group-Icons_"):
        m = _GROUP.match(filename)
        if not m or len(p.parts) != _GROUP_PATH_PARTS:
            raise IconParseError(f"unexpected group icon path: {path}")
        name = m["name"]
        return ParsedIcon(
            provider_id="aws",
            icon_set=IconSet.GROUP,
            key=f"aws/group/{slugify(name)}",
            slug=slugify(name),
            name=humanize(name),
            service_name=None,
            category=None,
            category_name=None,
            source_prefix="Group",
            size=int(m["size"]),
            theme=_theme(m["theme"]),
            release=release,
            source_path=str(p),
        )

    if root.startswith("Category-Icons_"):
        m = _CATEGORY.match(filename)
        if not m:
            raise IconParseError(f"unexpected category icon path: {path}")
        name = m["name"]
        return ParsedIcon(
            provider_id="aws",
            icon_set=IconSet.CATEGORY,
            key=f"aws/category/{slugify(name)}",
            slug=slugify(name),
            name=humanize(name),
            service_name=None,
            category=slugify(name),
            category_name=humanize(name),
            source_prefix="Arch-Category",
            size=int(m["size"]),
            theme=IconTheme.DEFAULT,
            release=release,
            source_path=str(p),
        )

    raise IconParseError(f"unknown icon package folder: {root}")
