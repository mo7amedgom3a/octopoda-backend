"""Requirements the agents ask for before designing a workload (pure, deterministic).

The person answers **choices**, never open questions: how many people use the app, when, the
monthly budget, the availability they need and the data they keep. ``BANK`` is the fixed set the
model may reword (``tailor``) and extend with at most ``MAX_EXTRA`` repo-specific choice questions;
anything that does not validate falls back to the bank. ``sizing`` maps the answers to a tier
(lean / standard / resilient) the IaC recipe and prompt use, and ``shift`` moves it one step when
the person asks for a cheaper or more resilient design at review.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.modules.agents.application.skills.base import SkillContext

MAX_QUESTIONS = 7
MAX_EXTRA = 2
MIN_OPTIONS, MAX_OPTIONS = 2, 5
TIERS = ("lean", "standard", "resilient")
_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


@dataclass(frozen=True, slots=True)
class Option:
    id: str
    label: str
    hint: str = ""


@dataclass(frozen=True, slots=True)
class Question:
    id: str
    prompt: str
    options: tuple[Option, ...]
    multi: bool = False
    recommended: str | None = None
    why: str = ""

    def option(self, option_id: str) -> Option | None:
        return next((item for item in self.options if item.id == option_id), None)

    def as_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["options"] = [asdict(item) for item in self.options]
        return data


def _q(
    qid: str,
    prompt: str,
    options: list[tuple[str, str, str]],
    recommended: str,
    why: str,
    *,
    multi: bool = False,
) -> Question:
    return Question(qid, prompt, tuple(Option(*item) for item in options), multi, recommended, why)


BANK: dict[str, Question] = {
    item.id: item
    for item in (
        _q(
            "users",
            "How many people will use it in a month?",
            [
                ("lt100", "Under 100", "a pilot or an internal tool"),
                ("100_1k", "100 to 1,000", "a small shop or team"),
                ("1k_10k", "1,000 to 10,000", "a growing business"),
                ("gt10k", "Over 10,000", "public, marketing-driven traffic"),
            ],
            "100_1k",
            "Sizes the database and the function concurrency.",
        ),
        _q(
            "activity",
            "When is it busy?",
            [
                ("business", "Business hours", "quiet nights and weekends"),
                ("evenings", "Evenings and weekends", "consumer shopping hours"),
                ("steady", "Around the clock", "steady traffic 24/7"),
                ("spiky", "Spiky campaigns", "sales, launches, ads"),
            ],
            "evenings",
            "Idle hours let a serverless database pause and cost nothing.",
        ),
        _q(
            "budget",
            "What monthly AWS budget should it fit?",
            [
                ("lt50", "Under $50", "the leanest serverless setup"),
                ("50_200", "$50 to $200", "room for always-on capacity"),
                ("200_1k", "$200 to $1,000", "multi-AZ and headroom"),
                ("gt1k", "Over $1,000", "resilience first"),
            ],
            "lt50",
            "Caps what the design may spend; the proposal shows the real estimate.",
        ),
        _q(
            "availability",
            "How much downtime is acceptable?",
            [
                ("best_effort", "Some is fine", "minutes to restore from backup"),
                ("business", "Little, during business hours", "fast restart, single AZ"),
                ("high", "Must stay up", "a standby in another Availability Zone"),
            ],
            "business",
            "Decides between a single database writer and a multi-AZ standby.",
        ),
        _q(
            "data",
            "What data does it keep?",
            [
                ("public", "Public catalog only", "products, pages, images"),
                ("customers", "Customer details", "names, phones, addresses"),
                ("payments", "Card payments", "PCI scope"),
            ],
            "customers",
            "Sets encryption, secrets and the edge protection the design needs.",
        ),
    )
}
DEFAULT_ORDER = ("users", "activity", "budget", "availability", "data")


def questionnaire(repository: dict[str, Any] | None = None) -> list[Question]:
    """The default questions, plus one about the admin page when the repo has one."""
    questions = [BANK[qid] for qid in DEFAULT_ORDER]
    known = repository or {}
    paths = " ".join(
        [*map(str, known.get("paths") or []), *(str(item.get("path", "")) for item in known.get("files", []))]
    )
    texts = " ".join(str(item.get("content", "")) for item in known.get("files", []))
    if "admin" in paths.lower() or "/admin" in texts:
        questions.append(
            _q(
                "admin",
                "The app has an admin page. Who should reach it?",
                [
                    ("public", "Anyone with the password", "as it works today"),
                    ("restricted", "Only our office IPs", "an allow-list at the edge"),
                    ("off", "Turn it off in the cloud", "manage orders another way"),
                ],
                "public",
                "Decides whether the edge restricts /admin.",
            )
        )
    return questions


def tailor(base: list[Question], proposed: list[dict[str, Any]] | None) -> list[Question]:
    """Accept the model's rewording of bank questions (prompt and why only; options stay the
    bank's) and up to ``MAX_EXTRA`` new choice questions that validate. Anything else is ignored."""
    if not proposed:
        return base
    by_id = {item.id: item for item in base}
    out = list(base)
    extra = 0
    for raw in proposed[: MAX_QUESTIONS * 2]:
        qid = str(raw.get("id") or "")
        prompt_text = str(raw.get("prompt") or "").strip()[:200]
        why = str(raw.get("why") or "").strip()[:200]
        if qid in by_id:
            current = by_id[qid]
            index = out.index(current)
            out[index] = Question(
                qid,
                prompt_text or current.prompt,
                current.options,
                current.multi,
                current.recommended,
                why or current.why,
            )
            continue
        if extra >= MAX_EXTRA or len(out) >= MAX_QUESTIONS or not _ID.match(qid) or not prompt_text:
            continue
        options = _options(raw.get("options"))
        if options is None:
            continue
        recommended = str(raw.get("recommended") or "")
        out.append(
            Question(
                qid,
                prompt_text,
                options,
                bool(raw.get("multi")),
                recommended if any(item.id == recommended for item in options) else options[0].id,
                why,
            )
        )
        extra += 1
    return out


def _options(raw: Any) -> tuple[Option, ...] | None:
    if not isinstance(raw, list) or not MIN_OPTIONS <= len(raw) <= MAX_OPTIONS:
        return None
    options: list[Option] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        oid, label = str(item.get("id") or ""), str(item.get("label") or "").strip()[:80]
        if not _ID.match(oid) or not label or any(opt.id == oid for opt in options):
            return None
        options.append(Option(oid, label, str(item.get("hint") or "").strip()[:120]))
    return tuple(options)


def interrupt_payload(
    questions: list[Question], prompt_text: str, *, allow_note: bool = True
) -> dict[str, Any]:
    return {
        "kind": "choices",
        "prompt": prompt_text,
        "questions": [item.as_json() for item in questions],
        "allowNote": allow_note,
    }


class AnswerError(ValueError):
    """The answers do not match the questions that were asked."""


def validate_answers(interrupt: dict[str, Any], answers: dict[str, Any]) -> dict[str, list[str]]:
    """Every question answered with known option ids (one, or several for ``multi``)."""
    questions = interrupt.get("questions") or []
    clean: dict[str, list[str]] = {}
    for question in questions:
        qid = str(question.get("id"))
        given = answers.get(qid)
        chosen = [given] if isinstance(given, str) else list(given) if isinstance(given, list) else []
        chosen = [str(item) for item in chosen]
        allowed = {str(option.get("id")) for option in question.get("options") or []}
        if not chosen:
            raise AnswerError(f"Answer the question '{question.get('prompt', qid)}'")
        if len(chosen) > 1 and not question.get("multi"):
            raise AnswerError(f"Pick one option for '{question.get('prompt', qid)}'")
        unknown = [item for item in chosen if item not in allowed]
        if unknown:
            raise AnswerError(f"Unknown option {unknown[0]!r} for '{question.get('prompt', qid)}'")
        clean[qid] = list(dict.fromkeys(chosen))
    extra = set(answers) - {str(question.get("id")) for question in questions}
    if extra:
        raise AnswerError(f"Unknown question {sorted(extra)[0]!r}")
    return clean


def answer_labels(interrupt: dict[str, Any], answers: dict[str, list[str]]) -> list[str]:
    """``["How many people…: 100 to 1,000", …]``, readable in the transcript."""
    lines: list[str] = []
    for question in interrupt.get("questions") or []:
        qid = str(question.get("id"))
        labels = {str(option.get("id")): str(option.get("label")) for option in question.get("options") or []}
        chosen = [labels.get(item, item) for item in answers.get(qid, [])]
        if chosen:
            lines.append(f"{_short(str(question.get('prompt') or qid))}: {', '.join(chosen)}")
    return lines


def _short(prompt_text: str) -> str:
    return prompt_text.rstrip("?").strip()


def recommended_answers(questions: list[Question]) -> dict[str, list[str]]:
    return {item.id: [item.recommended or item.options[0].id] for item in questions}


# --- sizing ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Sizing:
    tier: str
    aurora_min_acu: float
    aurora_max_acu: float
    auto_pause_seconds: int | None  # Aurora Serverless v2 scales to 0 ACU after this idle time
    reader: bool  # a second (reader) instance in another AZ for failover
    lambda_memory: int
    backup_days: int
    deletion_protection: bool
    notes: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


_USERS = {"lt100": 0, "100_1k": 0, "1k_10k": 1, "gt10k": 2}
_BUDGET = {"lt50": 0, "50_200": 1, "200_1k": 1, "gt1k": 2}
_AVAILABILITY = {"best_effort": 0, "business": 0, "high": 2}


def tier_of(answers: dict[str, list[str]]) -> tuple[int, list[str]]:
    """What the workload needs (users, availability), capped by what the budget allows."""
    first = {key: values[0] for key, values in answers.items() if values}
    need = max(_USERS.get(first.get("users", ""), 0), _AVAILABILITY.get(first.get("availability", ""), 0))
    allow = _BUDGET.get(first.get("budget", ""), 2)
    notes: list[str] = []
    if need > allow:
        notes.append(
            f"The budget limits the design to the {TIERS[allow]} tier; the answers ask for {TIERS[need]}."
        )
    return min(need, allow), notes


def sizing(answers: dict[str, list[str]], *, shift: int = 0) -> Sizing:
    base, notes = tier_of(answers)
    tier = max(0, min(len(TIERS) - 1, base + shift))
    if shift:
        notes.append(f"Adjusted at review from {TIERS[base]} to {TIERS[tier]}.")
    first = {key: values[0] for key, values in answers.items() if values}
    idle = first.get("activity") in {"business", "evenings", "spiky"}
    if tier == 0:
        return Sizing(
            "lean",
            0.0 if idle else 0.5,
            2.0,
            300 if idle else None,
            False,
            512,
            7,
            False,
            [*notes, "Aurora Serverless v2 pauses when idle, so quiet hours cost only storage."]
            if idle
            else notes,
        )
    if tier == 1:
        return Sizing("standard", 0.5, 4.0, None, False, 1024, 7, True, notes)
    return Sizing("resilient", 1.0, 8.0, None, True, 1024, 14, True, notes)


def summary(
    answers: dict[str, list[str]], questions: list[dict[str, Any]], *, shift: int = 0
) -> dict[str, Any]:
    """What the report and the session keep: the raw answers, readable labels and the sizing."""
    interrupt = {"questions": questions}
    return {
        "answers": answers,
        "labels": answer_labels(interrupt, answers),
        "questions": questions,
        "shift": shift,
        "sizing": sizing(answers, shift=shift).as_json(),
    }


#: Upper bound of each budget answer, in cents per month (``None``: no cap).
BUDGET_CAP_CENTS: dict[str, int | None] = {"lt50": 5_000, "50_200": 20_000, "200_1k": 100_000, "gt1k": None}


def budget_label(answers: dict[str, list[str]]) -> str:
    chosen = (answers.get("budget") or [""])[0]
    option = BANK["budget"].option(chosen)
    return option.label if option is not None else ""


def record_budget_fit(report: dict[str, Any]) -> None:
    """After the proposal is priced: does the real estimate fit the budget the person chose?"""
    known = report.get("requirements") or {}
    cost = report.get("cost") or {}
    chosen = ((known.get("answers") or {}).get("budget") or [""])[0]
    if chosen not in BUDGET_CAP_CENTS or "proposedCents" not in cost:
        return
    cap = BUDGET_CAP_CENTS[chosen]
    proposed = int(cost["proposedCents"])
    report["budgetFit"] = {
        "budget": budget_label(known.get("answers") or {}),
        "capCents": cap,
        "proposedCents": proposed,
        "fits": cap is None or proposed <= cap,
    }


def restore(saved: Any) -> dict[str, Any] | None:
    """Requirements kept on the session (answers, questions, shift, note) → a full summary with
    the sizing recomputed (sizing rules may have changed since they were answered)."""
    if not isinstance(saved, dict) or not isinstance(saved.get("answers"), dict):
        return None
    answers = {
        str(key): [str(item) for item in value]
        for key, value in saved["answers"].items()
        if isinstance(value, list)
    }
    restored = summary(answers, list(saved.get("questions") or []), shift=int(saved.get("shift") or 0))
    if saved.get("note"):
        restored["note"] = str(saved["note"])[:1000]
    return restored


async def assume(ctx: SkillContext) -> None:
    """A run that cannot pause (mock / in-process) designs to the session's earlier answers or
    the recommended ones, and says which."""
    known = restore(ctx.request.context.get("requirements"))
    if known is not None:
        ctx.report["requirements"] = known
        return
    questions = questionnaire()
    ctx.report["requirements"] = {
        **summary(recommended_answers(questions), [item.as_json() for item in questions]),
        "assumed": True,
    }
    await ctx.say(
        "I could not stop to ask about your requirements in this run, so I assumed: "
        + "; ".join(ctx.report["requirements"]["labels"])
        + ".\n\n"
    )


REVIEW_QUESTION = "decision"


def review_payload(tier: str, prompt_text: str) -> dict[str, Any]:
    """The go/no-go before the proposal: create it, or redesign one tier cheaper or sturdier."""
    options = [Option("create", "Create the proposal", "the reviewer prepares it for you")]
    if tier != TIERS[0]:
        options.append(Option("cheaper", "Make it cheaper", "one tier leaner"))
    if tier != TIERS[-1]:
        options.append(Option("resilient", "Make it more resilient", "one tier sturdier"))
    options.append(Option("cancel", "Cancel", "no proposal"))
    question = Question(REVIEW_QUESTION, "How should I continue?", tuple(options), False, "create", "")
    return {**interrupt_payload([question], prompt_text, allow_note=False), "stage": "review"}


__all__ = [
    "BANK",
    "BUDGET_CAP_CENTS",
    "MAX_EXTRA",
    "REVIEW_QUESTION",
    "TIERS",
    "AnswerError",
    "Option",
    "Question",
    "Sizing",
    "answer_labels",
    "assume",
    "budget_label",
    "interrupt_payload",
    "questionnaire",
    "recommended_answers",
    "record_budget_fit",
    "restore",
    "review_payload",
    "sizing",
    "summary",
    "tailor",
    "tier_of",
    "validate_answers",
]
