"""What the models are asked to return (validated JSON)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Specialist = Literal["iac", "security", "cost", "advisor"]


class Route(BaseModel):
    change: bool = Field(description="the person asks for a change (not just a question)")
    steps: list[Specialist] = Field(default_factory=list, max_length=4)
    question: str | None = Field(default=None, description="a clarifying question, only if needed")
    needs_requirements: bool = Field(
        default=False,
        description="designing a new workload or app: ask users/activity/budget/availability first",
    )
    adds: list[str] = Field(
        default_factory=list,
        max_length=6,
        description=(
            "type keys of new networked resources the request adds, whose placement the person "
            "chooses: aws_instance, aws_db_instance, aws_rds_cluster, aws_lb, aws_ecs_service"
        ),
    )
    rationale: str = ""


class Declaration(BaseModel):
    alias: str = Field(description="catalog DSL alias, e.g. lambda, sqs, s3, rds, subnet")
    handle: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")
    parent: str | None = None
    #: Companion owner: `iam-role <handle> of <lambda>`. Required companions of a Lambda use it.
    owner: str | None = None
    #: Rename an existing handle: `lambda <new> was <old>`. The component id is kept.
    was: str | None = None
    attrs: dict[str, Any] = Field(default_factory=dict)


class Connection(BaseModel):
    source: str
    target: str
    intent: str = "triggers"


class OctoDraft(BaseModel):
    declarations: list[Declaration] = Field(default_factory=list, max_length=40)
    edges: list[Connection] = Field(default_factory=list, max_length=60)
    rationale: str = ""


class Selection(BaseModel):
    keep: list[int] = Field(default_factory=list, description="indices of the candidates to keep")
    advice: list[str] = Field(default_factory=list, max_length=4)


class Classification(BaseModel):
    handle: str
    typeKey: str | None = None  # noqa: N815 - matches the catalog's field name
    confidence: float = Field(default=0.0, ge=0, le=1)
    reason: str = ""


class Classifications(BaseModel):
    items: list[Classification] = Field(default_factory=list)


class ChoiceOption(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    label: str = Field(max_length=80)
    hint: str = ""


class ChoiceQuestion(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    prompt: str = Field(max_length=200)
    options: list[ChoiceOption] = Field(default_factory=list, max_length=5)
    multi: bool = False
    recommended: str | None = None
    why: str = ""


class Questionnaire(BaseModel):
    findings: str = Field(default="", description="2-4 sentences: what the app is and what it needs")
    questions: list[ChoiceQuestion] = Field(default_factory=list, max_length=8)


class TfPlanDraft(BaseModel):
    """The Terraform planner's answer: a ``TerraformGenerationSpec`` (checked by the tools)."""

    summary: str = Field(default="", max_length=1500, description="2-4 sentences for the reviewer")
    spec: dict[str, Any] = Field(description="the TerraformGenerationSpec (see spec_schema)")
