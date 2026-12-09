"""What a repository contains: infrastructure-as-code stacks and the application's shape.

Both ``git_integration`` (repository onboarding, sync reports) and ``agents`` (the requirements
flow reads a repository before designing) classify the same files, so the rule lives here once.

Pure text work over paths and file contents the caller already fetched: no I/O, no parsing of
untrusted YAML/JSON (line-anchored regexes only), nothing is ever executed (no CDK/Pulumi synth).
Results are bounded so they can go into a report or a prompt as they are.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

MAX_STACKS = 20
MAX_STACK_FILES = 25
MAX_SNIFF_CHARS = 64_000  # only the head of a file is sniffed for markers

# Stack types. Only ``terraform`` is imported one-to-one; the others are design input.
TERRAFORM = "terraform"
CLOUDFORMATION = "cloudformation"
SAM = "sam"
CDK = "cdk"
PULUMI = "pulumi"
SERVERLESS = "serverless"
KUBERNETES = "kubernetes"
HELM = "helm"
COMPOSE = "compose"
DOCKERFILE = "dockerfile"
CI = "ci"

#: Stack types that describe deployable cloud infrastructure (as opposed to build/CI tooling).
IAC_TYPES = (TERRAFORM, CLOUDFORMATION, SAM, CDK, PULUMI, SERVERLESS, KUBERNETES, HELM)

_CFN_VERSION = re.compile(r"^\s*[\"']?AWSTemplateFormatVersion[\"']?\s*:", re.MULTILINE)
_CFN_RESOURCE = re.compile(r"^\s*[\"']?Type[\"']?\s*:\s*[\"']?AWS::[A-Za-z0-9]+::", re.MULTILINE)
_CFN_RESOURCES = re.compile(r"^[\"']?Resources[\"']?\s*:", re.MULTILINE)
_SAM_TRANSFORM = re.compile(r"AWS::Serverless(?:-\d{4}-\d{2}-\d{2})?", re.MULTILINE)
_K8S_API = re.compile(r"^apiVersion\s*:\s*\S+", re.MULTILINE)
_K8S_KIND = re.compile(r"^kind\s*:\s*[A-Z][A-Za-z]+", re.MULTILINE)
_COMPOSE_SERVICES = re.compile(r"^services\s*:", re.MULTILINE)

_COMPOSE_NAMES = {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
_SERVERLESS_NAMES = {"serverless.yml", "serverless.yaml", "serverless.ts", "serverless.json"}
_PULUMI_NAMES = {"pulumi.yaml", "pulumi.yml"}
_YAML_JSON = (".yaml", ".yml", ".json", ".template")

_TECHNOLOGIES = (
    ("Flask", re.compile(r"\bflask\b", re.IGNORECASE)),
    ("Django", re.compile(r"\bdjango\b", re.IGNORECASE)),
    ("FastAPI", re.compile(r"\bfastapi\b", re.IGNORECASE)),
    ("Spring", re.compile(r"\bspring-boot\b|\borg\.springframework\b", re.IGNORECASE)),
    ("Rails", re.compile(r"\brails\b", re.IGNORECASE)),
    ("Laravel", re.compile(r"\blaravel\b", re.IGNORECASE)),
    ("React", re.compile(r"\breact\b", re.IGNORECASE)),
    (
        "Next.js",
        re.compile(
            r"\bnext\.js\b|[\"']next[\"']\s*:|\bnext\s+(?:dev|build|start)\b",
            re.IGNORECASE,
        ),
    ),
    ("Vue", re.compile(r"\bvue(?:\.js)?\b", re.IGNORECASE)),
    ("Express", re.compile(r"\bexpress\b", re.IGNORECASE)),
    ("NestJS", re.compile(r"@nestjs/", re.IGNORECASE)),
    ("MySQL", re.compile(r"\bmysql\b|pymysql", re.IGNORECASE)),
    ("PostgreSQL", re.compile(r"\bpostgres(?:ql)?\b|psycopg", re.IGNORECASE)),
    ("SQLite", re.compile(r"\bsqlite\b", re.IGNORECASE)),
    ("MongoDB", re.compile(r"\bmongodb\b|pymongo|mongoose", re.IGNORECASE)),
    ("Redis", re.compile(r"\bredis\b", re.IGNORECASE)),
    ("DynamoDB", re.compile(r"\bdynamodb\b", re.IGNORECASE)),
    ("RabbitMQ", re.compile(r"\brabbitmq\b|\bamqp\b|\bpika\b", re.IGNORECASE)),
    ("Kafka", re.compile(r"\bkafka\b", re.IGNORECASE)),
    ("Celery", re.compile(r"\bcelery\b", re.IGNORECASE)),
    ("Docker Compose", re.compile(r"docker[- ]compose|compose\.ya?ml", re.IGNORECASE)),
)
FRAMEWORKS = frozenset(
    {
        "Flask",
        "Django",
        "FastAPI",
        "Spring",
        "Rails",
        "Laravel",
        "React",
        "Next.js",
        "Vue",
        "Express",
        "NestJS",
    }
)
DATABASES = frozenset({"MySQL", "PostgreSQL", "SQLite", "MongoDB", "Redis", "DynamoDB"})
MESSAGING = frozenset({"RabbitMQ", "Kafka", "Celery"})

_LANGUAGES = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".java": "Java",
    ".kt": "Kotlin",
    ".rb": "Ruby",
    ".php": "PHP",
    ".cs": "C#",
    ".rs": "Rust",
}
_ASSET_DIRS = ("images/", "static/", "public/", "assets/")


@dataclass(frozen=True)
class InfraStack:
    """One infrastructure stack: its type, the folder it lives in and the files that prove it."""

    type: str
    root: str
    files: tuple[str, ...]
    evidence: str

    @property
    def importable(self) -> bool:
        return self.type == TERRAFORM

    def to_dict(self) -> dict[str, object]:
        return {
            "type": self.type,
            "root": self.root,
            "files": list(self.files),
            "evidence": self.evidence,
            "importable": self.importable,
        }


@dataclass(frozen=True)
class AppProfile:
    languages: tuple[str, ...] = ()
    technologies: tuple[str, ...] = ()
    frameworks: tuple[str, ...] = ()
    databases: tuple[str, ...] = ()
    messaging: tuple[str, ...] = ()
    asset_directories: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "languages": list(self.languages),
            "technologies": list(self.technologies),
            "frameworks": list(self.frameworks),
            "databases": list(self.databases),
            "messaging": list(self.messaging),
            "assetDirectories": list(self.asset_directories),
        }


@dataclass(frozen=True)
class Inventory:
    stacks: tuple[InfraStack, ...] = ()
    app: AppProfile = field(default_factory=AppProfile)
    truncated: bool = False

    @property
    def has_terraform(self) -> bool:
        return any(stack.type == TERRAFORM for stack in self.stacks)

    @property
    def has_iac(self) -> bool:
        return any(stack.type in IAC_TYPES for stack in self.stacks)

    @property
    def other_iac(self) -> tuple[InfraStack, ...]:
        """Infrastructure the platform reads as design input but does not import one-to-one."""
        return tuple(stack for stack in self.stacks if not stack.importable)

    @property
    def summary(self) -> str:
        if not self.stacks and not self.app.technologies:
            return "No infrastructure or recognised application stack was found."
        parts: list[str] = []
        iac = sorted({stack.type for stack in self.stacks if stack.type in IAC_TYPES})
        tooling = sorted({stack.type for stack in self.stacks if stack.type not in IAC_TYPES})
        if iac:
            parts.append(f"Infrastructure-as-code: {', '.join(iac)}.")
        else:
            parts.append("No infrastructure-as-code was found.")
        if tooling:
            parts.append(f"Build and runtime files: {', '.join(tooling)}.")
        if self.app.languages:
            parts.append(f"Languages: {', '.join(self.app.languages)}.")
        if self.app.frameworks:
            parts.append(f"Frameworks: {', '.join(self.app.frameworks)}.")
        if self.app.databases:
            parts.append(f"Data stores: {', '.join(self.app.databases)}.")
        return " ".join(parts)

    def to_dict(self) -> dict[str, object]:
        return {
            "summary": self.summary,
            "hasTerraform": self.has_terraform,
            "hasIac": self.has_iac,
            "stacks": [stack.to_dict() for stack in self.stacks],
            "app": self.app.to_dict(),
            "truncated": self.truncated,
        }


def match_technologies(text: str) -> list[str]:
    """Known frameworks, data stores and tools mentioned in ``text`` (manifests, README)."""
    return [name for name, pattern in _TECHNOLOGIES if pattern.search(text)]


def profile_app(paths: Iterable[str], files: Mapping[str, str]) -> AppProfile:
    """Languages by file extension, technologies by manifest/README text."""
    path_list = [path for path in paths if path]
    counts: dict[str, int] = {}
    for path in path_list:
        language = _LANGUAGES.get(posixpath.splitext(path)[1].lower())
        if language:
            counts[language] = counts.get(language, 0) + 1
    languages = tuple(name for name, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    text = "\n".join(content[:MAX_SNIFF_CHARS] for path, content in files.items() if _is_profile_source(path))
    technologies = tuple(match_technologies(text))
    return AppProfile(
        languages=languages[:6],
        technologies=technologies,
        frameworks=tuple(name for name in technologies if name in FRAMEWORKS),
        databases=tuple(name for name in technologies if name in DATABASES),
        messaging=tuple(name for name in technologies if name in MESSAGING),
        asset_directories=tuple(
            directory.rstrip("/")
            for directory in _ASSET_DIRS
            if any(path.startswith(directory) for path in path_list)
        ),
    )


def detect_inventory(paths: Iterable[str], files: Mapping[str, str]) -> Inventory:
    """Classify a repository from its tree (``paths``) and the text files the caller holds."""
    path_list = sorted({path for path in paths if path} | set(files))
    found: dict[tuple[str, str], list[str]] = {}
    evidence: dict[tuple[str, str], str] = {}

    def add(kind: str, root: str, path: str, why: str) -> None:
        key = (kind, root)
        found.setdefault(key, []).append(path)
        evidence.setdefault(key, why)

    for path in path_list:
        name = posixpath.basename(path)
        lower = name.lower()
        folder = posixpath.dirname(path) or "."
        if lower.endswith((".tf", ".tofu")):
            add(TERRAFORM, folder, path, "Terraform configuration (.tf)")
        elif lower == "cdk.json":
            add(CDK, folder, path, "cdk.json")
        elif lower in _PULUMI_NAMES:
            add(PULUMI, folder, path, "Pulumi project file")
        elif lower in _SERVERLESS_NAMES:
            add(SERVERLESS, folder, path, "Serverless Framework config")
        elif lower == "chart.yaml":
            add(HELM, folder, path, "Helm Chart.yaml")
        elif lower in _COMPOSE_NAMES:
            add(COMPOSE, folder, path, "Docker Compose file")
        elif lower == "dockerfile" or lower.startswith("dockerfile."):
            add(DOCKERFILE, folder, path, "Dockerfile")
        elif path.startswith(".github/workflows/") and lower.endswith((".yml", ".yaml")):
            add(CI, ".github/workflows", path, "GitHub Actions workflow")
        elif lower.endswith(_YAML_JSON) and path in files and not _inside_helm_templates(path):
            kind, why = _sniff(files[path])
            if kind:
                add(kind, folder, path, why)

    stacks = [
        InfraStack(
            type=kind,
            root=root,
            files=tuple(sorted(found[(kind, root)])[:MAX_STACK_FILES]),
            evidence=evidence[(kind, root)],
        )
        for kind, root in found
    ]
    stacks.sort(key=lambda stack: (_rank(stack.type), stack.root.count("/"), stack.root))
    return Inventory(
        stacks=tuple(stacks[:MAX_STACKS]),
        app=profile_app(path_list, files),
        truncated=len(stacks) > MAX_STACKS,
    )


def _sniff(content: str) -> tuple[str, str]:
    head = content[:MAX_SNIFF_CHARS]
    if _SAM_TRANSFORM.search(head) and ("Transform" in head):
        return SAM, "AWS SAM template (Transform: AWS::Serverless)"
    if _CFN_VERSION.search(head) or (_CFN_RESOURCES.search(head) and _CFN_RESOURCE.search(head)):
        return CLOUDFORMATION, "CloudFormation template (AWS:: resource types)"
    if _K8S_API.search(head) and _K8S_KIND.search(head):
        return KUBERNETES, "Kubernetes manifest (apiVersion + kind)"
    if _COMPOSE_SERVICES.search(head) and re.search(r"^\s+image\s*:|^\s+build\s*:", head, re.MULTILINE):
        return COMPOSE, "Compose-style services file"
    return "", ""


def _inside_helm_templates(path: str) -> bool:
    """Helm ``templates/`` files are Go templates; the chart itself is the stack."""
    return "/templates/" in f"/{path}" and any(part == "templates" for part in path.split("/")[:-1])


def _is_profile_source(path: str) -> bool:
    name = posixpath.basename(path).lower()
    return (
        name.startswith("readme")
        or name
        in {
            "package.json",
            "requirements.txt",
            "pyproject.toml",
            "pipfile",
            "go.mod",
            "pom.xml",
            "build.gradle",
            "gemfile",
            "composer.json",
            "cargo.toml",
            "docker-compose.yml",
            "docker-compose.yaml",
            "compose.yml",
            "compose.yaml",
            "serverless.yml",
            "serverless.yaml",
            ".env.example",
        }
        or name in {"app.py", "main.py", "manage.py", "settings.py", "server.js", "index.js", "main.go"}
    )


_ORDER = (TERRAFORM, CLOUDFORMATION, SAM, CDK, PULUMI, SERVERLESS, KUBERNETES, HELM, COMPOSE, DOCKERFILE, CI)


def _rank(kind: str) -> int:
    return _ORDER.index(kind) if kind in _ORDER else len(_ORDER)


__all__ = [
    "IAC_TYPES",
    "AppProfile",
    "InfraStack",
    "Inventory",
    "detect_inventory",
    "match_technologies",
    "profile_app",
]
