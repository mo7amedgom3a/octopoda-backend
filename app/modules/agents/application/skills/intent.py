"""Keyword intent parsing (pure, deterministic): the mock router and the LangGraph fallback."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_WORDS = {
    "function": r"\b(lambdas?|functions?|workers?|consumers?|services?|apis?|backend|handlers?)\b",
    "queue": r"\b(queues?|sqs|async|messag\w*|events?|jobs?)\b",
    "dlq": r"\b(dlq|dead[- ]?letter|retr(?:y|ies))\b",
    "bucket": r"\b(buckets?|s3|storage|files?|uploads?|images?|invoices?|objects?)\b",
    "database": r"\b(databases?|db|postgres\w*|rds|mysql|sql)\b",
    "server": r"\b(ec2|instances?|servers?|vms?|virtual machines?|bastion|jump ?box)\b",
}
_PRODUCTION = re.compile(
    r"\b(production|prod|production[- ]ready|\d+k?\s*rps|scal\w+|highly available|ha|resilien\w*)\b"
)
_SECURITY = re.compile(
    r"\b(secur\w*|harden\w*|encrypt\w*|findings?|vulnerab\w*|complian\w*|checkov|risks?)\b"
)
_COST = re.compile(r"\b(costs?|cheap\w*|sav(?:e|ing|ings)|budget|pric\w*|spend\w*|bill\w*|optimi[sz]\w*)\b")
_RELIABILITY = re.compile(
    r"\b(reliab\w*|multi[- ]?az|backups?|availability|well[- ]architected|failover|durab\w*)\b"
)
_CHANGE = re.compile(
    r"\b(add|create|build|make|need|set ?up|deploy|introduce|generate|design|architect\b|suggest|recommend|"
    r"implement|harden|fix|reduce|optimi[sz]e|apply|attach|connect|enable|propose|improve|cut)\b"
)
_QUESTION = re.compile(
    r"^\s*(what|how|why|which|explain|show|list|tell|describe|summar\w*|is|are|does|do|can)\b"
)
_GITHUB_URL = re.compile(
    r"https://(?:www\.)?github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?", re.IGNORECASE
)
_BASE = re.compile(r"\bfor (?:the |an? |our |my )?([a-z][a-z0-9-]{1,30})\b")
_STOP = {
    "production",
    "prod",
    "the",
    "a",
    "an",
    "it",
    "me",
    "us",
    "this",
    "that",
    "my",
    "our",
    "now",
    "rps",
    "scale",
}


@dataclass(frozen=True, slots=True)
class Intent:
    text: str
    repository_url: str | None = None
    wants: frozenset[str] = field(default_factory=frozenset)
    base: str = "app"
    production: bool = False
    security: bool = False
    cost: bool = False
    reliability: bool = False
    change: bool = False
    question: bool = False

    @property
    def builds(self) -> bool:
        """Asks for new resources (the IaC agent has something to generate)."""
        return (
            bool(self.wants - {"dlq"})
            or ("dlq" in self.wants and "queue" in self.wants)
            or (self.repository_url is not None and self.change)
        )


def parse(text: str) -> Intent:
    lowered = text.lower()
    wants = frozenset(name for name, pattern in _WORDS.items() if re.search(pattern, lowered))
    if "dlq" in wants:
        wants = wants | {"queue"}
    change = bool(_CHANGE.search(lowered))
    question = (bool(_QUESTION.search(lowered)) or lowered.rstrip().endswith("?")) and not change
    repository = _GITHUB_URL.search(text)
    return Intent(
        text=text,
        repository_url=repository.group(0).rstrip(".,;:!?)]}\"'") if repository else None,
        wants=wants,
        base=_base(lowered),
        production=bool(_PRODUCTION.search(lowered)),
        security=bool(_SECURITY.search(lowered)),
        cost=bool(_COST.search(lowered)),
        reliability=bool(_RELIABILITY.search(lowered)) or "dlq" in wants,
        change=change,
        question=question,
    )


def _base(lowered: str) -> str:
    for match in _BASE.finditer(lowered):
        word = match.group(1).strip("-")
        if word not in _STOP and not word.isdigit():
            return word[:24]
    for noun in (
        "orders",
        "payments",
        "users",
        "billing",
        "checkout",
        "inventory",
        "notifications",
        "uploads",
    ):
        if noun in lowered:
            return noun
    return "app"


__all__ = ["Intent", "parse"]
