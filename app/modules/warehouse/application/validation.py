"""Change-set validation: plan + catalog snapshots + structural rules + JSON Schema.

The domain validators stay pure; this layer is where the catalog port, the graph repository and
``jsonschema`` meet. One instance per request (the catalog lookup caches per kind).

``overrides`` are validated against the kind's full JSON Schema, with one deliberate exception:
``required`` violations become warnings, not blocks (WH16). ``aws_subnet`` "requires" ``vpc_id``
and a Lambda "requires" ``role``, but both are supplied by the parent link or the exporter, so
demanding them here would reject every valid authoring action.
"""

from uuid import UUID

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaValidationError

from app.modules.warehouse.domain.catalog import KindSnapshot
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.change_set.pipeline import Plan, build_plan
from app.modules.warehouse.domain.change_set.validators import check_op_support, validate
from app.modules.warehouse.domain.entities import Component
from app.modules.warehouse.domain.exceptions import PlanError
from app.modules.warehouse.domain.repositories import GraphRepository
from app.modules.warehouse.domain.value_objects import (
    GraphSubject,
    Lifecycle,
    ValidationIssue,
    ValidationResult,
)
from app.modules.warehouse.ports.outbound import CatalogKindLookup
from app.shared.clock import utcnow
from app.shared.vocabulary import Severity


class ChangeSetValidator:
    def __init__(self, graph: GraphRepository, catalog: CatalogKindLookup) -> None:
        self._graph = graph
        self._catalog = catalog

    async def run(
        self,
        *,
        org_id: UUID,
        architecture_id: UUID,
        ops: list[ChangeOp],
        revision: int,
    ) -> tuple[Plan | None, ValidationResult]:
        """Plan and validate against the head; ``plan`` is ``None`` when anything blocks."""
        support = check_op_support(ops)
        if any(issue.blocking for issue in support):
            return None, _result(support)

        live = await self._graph.load_live_graph(org_id, architecture_id)
        try:
            plan = build_plan(
                ops,
                live,
                revision=revision,
                org_id=org_id,
                architecture_id=architecture_id,
            )
        except PlanError as exc:
            return None, _result([exc.issue()])

        kinds = await self._kinds(plan)
        _enrich(plan, kinds)
        issues = [*support, *validate(plan, live, kinds), *_schema_issues(plan, kinds)]
        result = _result(issues)
        return (plan if result.ok else None), result

    async def _kinds(self, plan: Plan) -> dict[str, KindSnapshot]:
        kinds: dict[str, KindSnapshot] = {}
        for component in plan.components.values():
            if component.lifecycle == Lifecycle.DELETED:
                continue
            type_key = component.resource_type_key
            if type_key in kinds:
                continue
            snapshot = await self._catalog.get(type_key)
            if snapshot is not None:
                kinds[type_key] = snapshot
        return kinds


def _enrich(plan: Plan, kinds: dict[str, KindSnapshot]) -> None:
    """Fill the catalog-owned projection: canonical kind, category, kind version."""
    for component in plan.components.values():
        kind = kinds.get(component.resource_type_key)
        if kind is None:
            continue
        component.canonical_kind_id = kind.canonical_kind
        component.category = kind.category
        component.kind_version = kind.kind_version


def _schema_issues(plan: Plan, kinds: dict[str, KindSnapshot]) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for subject_id, component in plan.components.items():
        if component.lifecycle == Lifecycle.DELETED:
            continue
        kind = kinds.get(component.resource_type_key)
        if kind is None or not kind.json_schema:
            continue
        index = plan.origin_index(GraphSubject.COMPONENT, subject_id)
        issues += [
            _schema_issue(error, component, index)
            for error in _sorted_errors(kind.json_schema, component.overrides)
            if error.validator != "required"
        ]
    return issues


def _sorted_errors(schema: dict[str, object], overrides: dict[str, object]) -> list[SchemaValidationError]:
    validator = Draft202012Validator(schema)
    errors = list(validator.iter_errors(overrides))
    return sorted(errors, key=lambda error: [str(part) for part in error.absolute_path])


def _schema_issue(error: SchemaValidationError, component: Component, index: int) -> ValidationIssue:
    pointer = "/".join(str(part) for part in error.absolute_path)
    path = f"/ops/{index}/component/overrides" + (f"/{pointer}" if pointer else "")
    return ValidationIssue(
        code=codes.ERROR_INVALID_OP,
        message=f"{component.resource_type_key}: {error.message}",
        severity=Severity.HIGH,
        blocking=True,
        path=path,
        target_id=component.id,
    )


def _result(issues: list[ValidationIssue]) -> ValidationResult:
    return ValidationResult(
        ok=not any(issue.blocking for issue in issues),
        issues=issues,
        checked_at=utcnow(),
    )
