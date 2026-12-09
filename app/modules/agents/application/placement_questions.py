"""Ask the person where networked resources go, from the catalog (``network.questions``).

Before designing, the run asks — as choices, recommended option first — the catalog's questions for
every networked kind the request adds: first the ones that depend on nothing (``tier``: private or
public), then the follow-ups their answers unlock (``access`` for a private instance: Session
Manager, an Instance Connect Endpoint, a bastion; ``inbound`` for a public one; who may reach a
private database). Each option carries its *effect*, so the person sees the consequence before
choosing. Pure functions; the graph node owns the interrupt.
"""

from __future__ import annotations

import re
from typing import Any

#: Networked kinds a request can add, recognised in the text when the router gives none.
KEYWORDS: dict[str, re.Pattern[str]] = {
    "aws_instance": re.compile(r"\b(ec2|instances?|servers?|vms?|virtual machines?|bastion|jump ?box)\b"),
    "aws_rds_cluster": re.compile(r"\baurora\b"),
    "aws_db_instance": re.compile(r"\b(rds|databases?|postgres\w*|mysql|mariadb|sql server)\b"),
    "aws_lb": re.compile(r"\b(load ?balanc\w*|alb|nlb|elb)\b"),
    "aws_ecs_service": re.compile(r"\b(ecs|fargate)\b"),
}
ASKABLE = frozenset(KEYWORDS)
_ADD = re.compile(
    r"\b(add|create|put|deploy|launch|provision|need|want|build|design|set ?up|spin ?up|run|host|place|new)\b"
)
SEPARATOR = ":"


#: Words before a mention that point at something that already exists ("the reporting instance").
_REFERENCE = re.compile(r"\b(the|existing|current|our|my|that|this|its|their|same)\s+(?:[\w-]+\s+){0,2}$")


def _new_mention(kind: str, lowered: str) -> bool | None:
    """``True`` when the text introduces a new one, ``False`` when it only refers to an existing
    one, ``None`` when it does not mention the kind at all (the router inferred it)."""
    found = list(KEYWORDS[kind].finditer(lowered))
    if not found:
        return None
    return any(not _REFERENCE.search(lowered[max(0, match.start() - 40) : match.start()]) for match in found)


def detect(text: str, suggested: list[str] | None = None) -> list[str]:
    """The networked kinds this request adds (the router's list first, else the keywords); a kind
    the text only refers to ("that the reporting instance reads") is not asked about."""
    lowered = text.lower()
    kinds = [kind for kind in suggested or [] if kind in ASKABLE]
    if not kinds:
        if not _ADD.search(lowered):
            return []
        kinds = [kind for kind, pattern in KEYWORDS.items() if pattern.search(lowered)]
    kinds = [kind for kind in kinds if _new_mention(kind, lowered) is not False]
    if "aws_rds_cluster" in kinds and "aws_db_instance" in kinds:
        kinds.remove("aws_db_instance")  # "an aurora database" is one cluster
    return list(dict.fromkeys(kinds))


def pending(profiles: dict[str, dict[str, Any]], answers: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """The questions askable now: not answered yet, and every answer they depend on is given."""
    found: list[dict[str, Any]] = []
    for kind, profile in profiles.items():
        given = answers.get(kind, {})
        for question in (profile.get("network") or {}).get("questions") or []:
            when = question.get("when") or {}
            if question["id"] in given or any(given.get(key) != value for key, value in when.items()):
                continue
            if any(key not in given for key in when):
                continue
            found.append({"kind": kind, "display": profile.get("displayName") or kind, **question})
    return found


def payload(items: list[dict[str, Any]], answers: dict[str, dict[str, str]]) -> dict[str, Any]:
    """The ``choices`` interrupt: one question per (kind, question), effects as option hints."""
    kinds = list(dict.fromkeys(item["kind"] for item in items))
    many = len(kinds) > 1
    questions = []
    for item in items:
        options = item.get("options") or []
        recommended = next((option["id"] for option in options if option.get("recommended")), None)
        questions.append(
            {
                "id": f"{item['kind']}{SEPARATOR}{item['id']}",
                "prompt": f"{item['display']}: {item['prompt']}" if many else item["prompt"],
                "options": [
                    {"id": option["id"], "label": option["label"], "hint": option.get("effect")}
                    for option in options
                ],
                "multi": False,
                **({"recommended": recommended} if recommended else {}),
                **({"why": item["why"]} if item.get("why") else {}),
            }
        )
    follow_up = any(answers.get(kind) for kind in kinds)
    names = ", ".join(dict.fromkeys(item["display"] for item in items))
    return {
        "kind": "choices",
        "stage": "placement",
        "prompt": (f"One more choice about the {names}." if follow_up else f"Where should the {names} go?")
        + " Each option says what it means for access and exposure.",
        "questions": questions,
        "allowNote": False,
    }


def merge(
    answer: Any, items: list[dict[str, Any]], answers: dict[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    """Fold the person's picks into ``answers``; an unanswered question takes its recommendation."""
    picked = (answer.get("answers") if isinstance(answer, dict) else None) or {}
    merged = {kind: dict(given) for kind, given in answers.items()}
    for item in items:
        key = f"{item['kind']}{SEPARATOR}{item['id']}"
        value = picked.get(key)
        if isinstance(value, list):
            value = value[0] if value else None
        options = {option["id"] for option in item.get("options") or []}
        if value not in options:
            value = next((o["id"] for o in item.get("options") or [] if o.get("recommended")), None)
        if value is not None:
            merged.setdefault(item["kind"], {})[item["id"]] = str(value)
    return merged


def assume(profiles: dict[str, dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Runs that cannot pause take the recommended option of every question that applies."""
    answers: dict[str, dict[str, str]] = {}
    while items := pending(profiles, answers):
        answers = merge({}, items, answers)
    return answers


def summary(profiles: dict[str, dict[str, Any]], answers: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """What was chosen and what it means: ``[{kind, display, question, answer, label, effect}]``."""
    rows: list[dict[str, Any]] = []
    for kind, given in answers.items():
        profile = profiles.get(kind) or {}
        for question in (profile.get("network") or {}).get("questions") or []:
            option = next(
                (o for o in question.get("options") or [] if o["id"] == given.get(question["id"])), None
            )
            if option is None:
                continue
            rows.append(
                {
                    "kind": kind,
                    "display": profile.get("displayName") or kind,
                    "question": question["id"],
                    "answer": option["id"],
                    "label": option["label"],
                    "effect": option.get("effect"),
                }
            )
    return rows


__all__ = ["ASKABLE", "assume", "detect", "merge", "payload", "pending", "summary"]
