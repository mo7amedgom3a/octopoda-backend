"""Generation plans: the planner's context, drafts, approval, edits, staleness."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest

from app.core.errors import ConflictError, ForbiddenError
from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.plans import SpecRejectedError, TerraformPlanService
from app.modules.terraform.domain.entities import TerraformPlan
from app.modules.terraform.domain.generation_spec import PlanStatus, TerraformGenerationSpec
from app.modules.terraform.domain.value_objects import CheckStep, ValidationReport
from app.modules.terraform.ports.outbound import KindRule, VersionSnapshot
from app.shared.authz import ActorContext, Role
from app.shared.vocabulary import ActorRef, ActorType
from tests.unit import terraform_factories as factory
from tests.unit.test_terraform_exporter import ARCH, ORG, FakeKinds, FakeSnapshots, _snapshot

GOOD = {
    "variables": [
        {
            "name": "db_instance_class",
            "type": "string",
            "description": "RDS instance class of the orders database",
            "default": "db.t3.medium",
            "binds": [{"component": "orders-db", "attr": "instance_class"}],
        }
    ]
}
BAD = {
    "variables": [
        {
            "name": "vpc_id",
            "type": "string",
            "description": "VPC",
            "default": "vpc-1",
            "binds": [{"component": "orders-igw", "attr": "vpc_id"}],
        }
    ]
}


class MemoryPlans:
    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, TerraformPlan] = {}

    async def insert(self, plan: TerraformPlan) -> TerraformPlan:
        self.rows[plan.id] = plan.model_copy(deep=True)
        return plan

    async def get(self, org_id: uuid.UUID, plan_id: uuid.UUID) -> TerraformPlan | None:
        plan = self.rows.get(plan_id)
        return plan.model_copy(deep=True) if plan and plan.org_id == org_id else None

    async def update(self, plan: TerraformPlan) -> TerraformPlan:
        self.rows[plan.id] = plan.model_copy(deep=True)
        return plan

    def _open(
        self, org_id: uuid.UUID, arc: uuid.UUID, statuses: tuple[PlanStatus, ...]
    ) -> list[TerraformPlan]:
        found = [
            p
            for p in self.rows.values()
            if p.org_id == org_id and p.architecture_id == arc and p.status in statuses
        ]
        return sorted(found, key=lambda p: (p.created_at, p.id), reverse=True)

    async def latest(self, org_id: uuid.UUID, arc: uuid.UUID) -> TerraformPlan | None:
        found = self._open(org_id, arc, (PlanStatus.DRAFT, PlanStatus.APPROVED))
        return found[0] if found else None

    async def approved(self, org_id: uuid.UUID, arc: uuid.UUID) -> TerraformPlan | None:
        found = self._open(org_id, arc, (PlanStatus.APPROVED,))
        return found[0] if found else None

    async def supersede_others(
        self, org_id: uuid.UUID, arc: uuid.UUID, keep: uuid.UUID, *, drafts_only: bool = False
    ) -> int:
        statuses = (PlanStatus.DRAFT,) if drafts_only else (PlanStatus.DRAFT, PlanStatus.APPROVED)
        changed = 0
        for plan in self._open(org_id, arc, statuses):
            if plan.id != keep:
                self.rows[plan.id] = plan.model_copy(update={"status": PlanStatus.SUPERSEDED})
                changed += 1
        return changed

    async def find(self, org_id: uuid.UUID, arc: uuid.UUID, *, limit: int) -> list[TerraformPlan]:
        return self._open(org_id, arc, tuple(PlanStatus))[:limit]


class HeadGraphs:
    def __init__(self, head: VersionSnapshot) -> None:
        self.head_snapshot = head

    async def head(self, org_id: uuid.UUID, architecture_id: uuid.UUID) -> VersionSnapshot | None:
        return self.head_snapshot

    async def proposal(self, org_id: uuid.UUID, proposal_id: uuid.UUID) -> VersionSnapshot | None:
        return None

    async def ops(self, org_id: uuid.UUID, architecture_id: uuid.UUID, ops: Any) -> VersionSnapshot | None:
        return None


@pytest.fixture(scope="module")
def catalog_rules() -> dict[str, KindRule]:
    return factory.rules()


@pytest.fixture
def world(catalog_rules: dict[str, KindRule]) -> tuple[TerraformPlanService, MemoryPlans, HeadGraphs]:
    head = _snapshot(catalog_rules)
    graphs = HeadGraphs(head)
    kinds = FakeKinds(catalog_rules)
    exporter = TerraformExporter(FakeSnapshots(head), kinds, drafts=graphs)
    plans = MemoryPlans()
    return TerraformPlanService(plans, drafts=graphs, kinds=kinds, exporter=exporter), plans, graphs


def actor(role: Role = Role.ENGINEER) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id=str(uuid.uuid4())),
        org_id=ORG,
        org_slug="acme",
        role=role,
        scopes=frozenset(),
    )


def spec(data: dict[str, Any]) -> TerraformGenerationSpec:
    return TerraformGenerationSpec.model_validate(data)


async def test_the_context_separates_literals_from_wired_attributes(world: Any) -> None:
    service, _, _ = world
    context = await service.context(ORG, ARCH)
    db = next(item for item in context.components if item.handle == "orders-db")
    assert db.literals["instance_class"] == "db.t3.medium"
    assert "db_subnet_group_name" in db.wired and "db_subnet_group_name" not in db.literals
    assert db.redacted == ("password",)
    assert context.head_revision == 2
    assert context.approved is None


async def test_a_draft_replaces_older_drafts_and_approval_supersedes_the_approved(world: Any) -> None:
    service, plans, _ = world
    person = actor()
    first = await service.save_draft(person, ARCH, spec(GOOD), base_revision=2)
    first_view = await service.approve(person, ARCH, first.id)
    assert first_view.plan.status is PlanStatus.APPROVED
    assert first_view.plan.approved_by == person.actor

    report = ValidationReport(passed=True, steps=[CheckStep(name="tflint", ok=True)])
    second = await service.save_draft(person, ARCH, spec(GOOD), base_revision=2, validation=report)
    third = await service.save_draft(person, ARCH, spec(GOOD), base_revision=2, summary="again")
    assert plans.rows[second.id].status is PlanStatus.SUPERSEDED  # a newer draft
    assert plans.rows[first.id].status is PlanStatus.APPROVED  # still in force

    await service.approve(person, ARCH, third.id)
    assert plans.rows[first.id].status is PlanStatus.SUPERSEDED
    assert (await service.approved_spec(ORG, ARCH)) == spec(GOOD)
    latest = await service.latest(person, ARCH)
    assert latest is not None and latest.plan.id == third.id


async def test_approval_needs_a_clean_check_and_a_draft(world: Any) -> None:
    service, _, _ = world
    person = actor()
    bad = await service.save_draft(person, ARCH, spec(BAD), base_revision=2)
    with pytest.raises(SpecRejectedError) as raised:
        await service.approve(person, ARCH, bad.id)
    assert raised.value.details["issues"][0]["code"] == "wired_attribute"

    good = await service.save_draft(person, ARCH, spec(GOOD), base_revision=2)
    await service.approve(person, ARCH, good.id)
    with pytest.raises(ConflictError):
        await service.approve(person, ARCH, good.id)


async def test_viewers_read_but_do_not_approve_or_edit(world: Any) -> None:
    service, _, _ = world
    draft = await service.save_draft(actor(), ARCH, spec(GOOD), base_revision=2)
    viewer = actor(Role.VIEWER)
    assert (await service.get(viewer, ARCH, draft.id)).plan.id == draft.id
    with pytest.raises(ForbiddenError):
        await service.approve(viewer, ARCH, draft.id)
    with pytest.raises(ForbiddenError):
        await service.edit(viewer, ARCH, draft.id, spec(GOOD))


async def test_an_edit_is_a_new_checked_draft(world: Any) -> None:
    service, plans, _ = world
    person = actor()
    draft = await service.save_draft(person, ARCH, spec(GOOD), base_revision=2)
    with pytest.raises(SpecRejectedError):
        await service.edit(person, ARCH, draft.id, spec(BAD))
    edited = await service.edit(
        person, ARCH, draft.id, spec({**GOOD, "locals": {"common_tags": {"Team": "orders"}}})
    )
    assert edited.plan.id != draft.id
    assert edited.plan.validation is None  # a person's edit is not sandbox-tested
    assert plans.rows[draft.id].status is PlanStatus.SUPERSEDED


async def test_a_plan_is_stale_once_the_head_moves(world: Any) -> None:
    service, _, graphs = world
    person = actor()
    draft = await service.save_draft(person, ARCH, spec(GOOD), base_revision=2)
    approved = await service.approve(person, ARCH, draft.id)
    assert approved.stale is False
    graphs.head_snapshot = replace(graphs.head_snapshot, graph_revision=5)
    view = await service.approved(person, ARCH)
    assert view is not None
    assert view.stale is True
    assert view.plan.status is PlanStatus.APPROVED  # still in force
    assert view.public_id.startswith("tfp_")


async def test_preview_renders_the_head_with_the_spec(world: Any) -> None:
    service, _, _ = world
    module = await service.preview(ORG, ARCH, spec(GOOD))
    assert "var.db_instance_class" in module.files["modules/data/main.tf"]
