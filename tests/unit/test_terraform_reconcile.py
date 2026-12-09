"""Reconcile: re-importing a repository makes the head match it, and nothing more (G3)."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import shutil
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.core.ids import IdPrefix, encode
from app.modules.dsl.domain.compiler import compile_document
from app.modules.dsl.domain.graph import GraphModel
from app.modules.dsl.domain.parser import parse
from app.modules.dsl.domain.semantics import check
from app.modules.evidence.application.source_scan import _read_plan, plan_commands
from app.modules.evidence.application.verify import PLAN_INPUTS_FILE, plan_inputs
from app.modules.evidence.infrastructure.sandbox.local import LocalSandbox
from app.modules.evidence.ports.outbound import ScanPlan
from app.modules.terraform.application.dto import ImportPlan
from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.importer import build_import
from app.modules.terraform.application.reconcile import (
    HeadComponent,
    HeadEdge,
    export_baseline,
    head_from_snapshot,
    reconcile,
)
from app.modules.terraform.application.sanitizer import sanitize_plan
from app.modules.terraform.ports.outbound import KindRule
from tests.unit import terraform_factories as factory
from tests.unit.dsl_factories import kind_index
from tests.unit.test_reference_architectures import ARCH, ORG, VERSION, _Kinds, _snapshot, _Snapshots

NAMESPACE = uuid.UUID("11111111-2222-3333-4444-555555555555")


@pytest.fixture(scope="module")
def rules() -> dict[str, KindRule]:
    return factory.rules()


def _import(plan: dict[str, Any], rules: dict[str, KindRule]) -> ImportPlan:
    sanitized = sanitize_plan(plan)
    return build_import(sanitized.document, rules, redacted=sanitized.redacted)


def _applied(result: ImportPlan, *, root: str = ".") -> tuple[list[HeadComponent], list[HeadEdge]]:
    """The head a first import produces once accepted (ids per address)."""
    ids = {c.address: uuid.uuid5(NAMESPACE, c.address) for c in result.components}
    head = [
        HeadComponent(
            id=ids[c.address],
            handle=c.handle,
            kind=c.kind,
            overrides=copy.deepcopy(c.overrides),
            injected={},
            tags=dict(c.tags),
            parent_id=ids[c.parent_address] if c.parent_address else None,
            source_refs=[{**ref, "root": root} for ref in c.source_refs],
        )
        for c in result.components
    ]
    edges = [
        HeadEdge(uuid.uuid5(NAMESPACE, f"e-{e.temp_id}"), ids[e.from_address], ids[e.to_address], e.intent)
        for e in result.edges
    ]
    return head, edges


def _resources(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return plan["resource_changes"]


def test_reimporting_the_same_repository_is_in_sync(rules: dict[str, KindRule]) -> None:
    imported = _import(factory.fixture_plan(), rules)
    head, edges = _applied(imported)
    plan = reconcile(imported, head, edges, rules)
    assert plan.in_sync, plan.ops[:5]
    assert plan.summary()["matchedBy"]["address"] == len(imported.components)


def test_a_changed_attribute_is_one_update(rules: dict[str, KindRule]) -> None:
    original = factory.fixture_plan()
    head, edges = _applied(_import(original, rules))
    changed = copy.deepcopy(original)
    target = next(r for r in _resources(changed) if r["type"] == "aws_lambda_function")
    target["change"]["after"]["memory_size"] = 2048
    plan = reconcile(_import(changed, rules), head, edges, rules)
    updates = [op for op in plan.ops if op["op"] == "component.update"]
    assert [op["path"] for op in updates] == ["/overrides/memory_size"]
    assert updates[0]["value"] == 2048
    assert not plan.added and not plan.removed


def test_a_deleted_resource_is_removed_but_platform_only_components_stay(rules: dict[str, KindRule]) -> None:
    original = factory.fixture_plan()
    imported = _import(original, rules)
    head, edges = _applied(imported)
    platform_only = HeadComponent(uuid.uuid4(), "added-on-canvas", "aws_sqs_queue", {}, {}, {}, None, [])
    head.append(platform_only)
    smaller = copy.deepcopy(original)
    victim = next(r for r in _resources(smaller) if r["type"] == "aws_sqs_queue")
    _resources(smaller).remove(victim)
    plan = reconcile(_import(smaller, rules), head, edges, rules)
    removed_handles = {c.handle for c in head if c.id in set(plan.removed)}
    assert len(plan.removed) == 1 and "added-on-canvas" not in removed_handles
    assert {op["op"] for op in plan.ops} <= {"component.remove", "edge.remove", "component.update"}


def test_another_roots_components_are_never_removed(rules: dict[str, KindRule]) -> None:
    imported = _import(factory.fixture_plan(), rules)
    head, edges = _applied(imported, root="infra/legacy")
    empty = ImportPlan(components=[], edges=[], coverage=imported.coverage, unmapped=[], ops=[])
    plan = reconcile(empty, head, edges, rules, root="octopoda")
    assert plan.in_sync


def test_exported_components_are_matched_by_tag_even_when_renamed(rules: dict[str, KindRule]) -> None:
    original = factory.fixture_plan()
    imported = _import(original, rules)
    head, edges = _applied(imported)
    # The platform renamed the handle; the exporter stamped the component id on the resource.
    queue = next(c for c in imported.components if c.kind == "aws_sqs_queue")
    head_queue = next(c for c in head if c.handle == queue.handle)
    head = [
        HeadComponent(
            id=c.id,
            handle="renamed-queue" if c.id == head_queue.id else c.handle,
            kind=c.kind,
            overrides=c.overrides,
            injected=c.injected,
            tags=c.tags,
            parent_id=c.parent_id,
            source_refs=[] if c.id == head_queue.id else c.source_refs,
        )
        for c in head
    ]
    tagged = copy.deepcopy(original)
    resource = next(r for r in _resources(tagged) if r["address"] == queue.address)
    tags = resource["change"]["after"].setdefault("tags", {}) or {}
    tags.update({"octopoda:managed": "true", "octopoda:component": encode(IdPrefix.COMPONENT, head_queue.id)})
    resource["change"]["after"]["tags"] = tags
    plan = reconcile(_import(tagged, rules), head, edges, rules)
    match = next(m for m in plan.matched if m.address == queue.address)
    assert match.how == "tag" and match.component_id == head_queue.id
    assert not plan.added and not plan.removed
    # The tag is the identity: no sourceRef churn, and the export tags never become user tags.
    assert not [op for op in plan.ops if op.get("targetId") == str(head_queue.id)]


def test_a_new_resource_is_added_with_temp_ids_wired_to_existing_parents(rules: dict[str, KindRule]) -> None:
    original = factory.fixture_plan()
    head, edges = _applied(_import(original, rules))
    bigger = copy.deepcopy(original)
    queue = copy.deepcopy(next(r for r in _resources(bigger) if r["type"] == "aws_sqs_queue"))
    queue["address"] = queue["address"].rsplit(".", 1)[0] + ".audit"
    queue["name"] = "audit"
    queue["change"]["after"]["name"] = "orders-audit"
    _resources(bigger).append(queue)
    plan = reconcile(_import(bigger, rules), head, edges, rules)
    adds = [op for op in plan.ops if op["op"] == "component.add"]
    assert [op["component"]["handle"] for op in adds] == ["orders-audit"]
    assert adds[0]["component"]["sourceRefs"][0]["root"] == "."
    assert not plan.removed


def test_rendered_defaults_do_not_churn(rules: dict[str, KindRule]) -> None:
    imported = _import(factory.fixture_plan(), rules)
    head, edges = _applied(imported)
    # A value the head holds as injected/default instead of an override is not a change.
    first = head[0]
    if not first.overrides:
        pytest.skip("fixture's first component has no overrides")
    key, value = next(iter(first.overrides.items()))
    head[0] = HeadComponent(
        first.id,
        first.handle,
        first.kind,
        {k: v for k, v in first.overrides.items() if k != key},
        {key: value},
        first.tags,
        first.parent_id,
        first.source_refs,
    )
    assert reconcile(imported, head, edges, rules).in_sync


# --- the real round trip: export → terraform plan → import → reconcile -------------------------

PLUGIN_CACHE = os.path.expanduser("~/.terraform.d/plugin-cache")
BACKEND = Path(__file__).resolve().parents[2]
ROUND_TRIP = [
    BACKEND / "examples" / "octopoda-cloud" / "octopoda-cloud.octo",
    BACKEND / "examples" / "octopoda-ai" / "octopoda-ai.octo",
    BACKEND / "examples" / "octopoda-platform" / "octopoda-platform.octo",
]


async def _plan(files: dict[str, str]) -> dict[str, Any]:

    files = {**files, PLAN_INPUTS_FILE: json.dumps(plan_inputs(files))}
    result = await LocalSandbox().run(
        ScanPlan(
            run_id="rt",
            workspace_id="ws_00000000000000000000000000",
            org_id="o",
            architecture_id="a",
            project_id="p",
            version_id="",
            graph_revision=0,
            observed_at="",
            sandbox_backend="local",
            files=files,
            commands=plan_commands(iac="terraform", plugin_dir=PLUGIN_CACHE),
            addresses={},
            source_addresses={},
        )
    )
    document, error = _read_plan(result.command)
    assert error is None, error
    assert document is not None
    return document


@pytest.mark.skipif(
    shutil.which("terraform") is None or not os.path.isdir(PLUGIN_CACHE),
    reason="needs terraform and a provider plugin cache",
)
@pytest.mark.parametrize("fixture", ROUND_TRIP, ids=["cloud", "ai", "platform"])
async def test_export_then_plan_then_reconcile_is_in_sync(fixture: Path, rules: dict[str, KindRule]) -> None:
    """What the platform pushes to the managed folder comes back as *no change* (G3 guarantee)."""

    document, _ = parse(await asyncio.to_thread(fixture.read_text, encoding="utf-8"))
    resolved, _ = check(document, kind_index(), architecture_name=fixture.stem)
    snapshot = _snapshot(compile_document(document, resolved, GraphModel([])).ops)
    module = await TerraformExporter(_Snapshots(snapshot), _Kinds(rules), layout="modules").render(
        ORG, ARCH, VERSION
    )
    assert module is not None
    plan_document = await _plan(dict(module.files))
    head, edges = head_from_snapshot(snapshot)

    imported = _import(plan_document, rules)
    # The export step plans what it renders: that import is the merge base it stores.
    baseline = export_baseline(module.addresses, module.files, imported)
    plan = reconcile(imported, head, edges, rules, baseline=baseline)
    summary = plan.summary()
    assert summary["added"] == 0, [
        op["component"]["handle"] for op in plan.ops if op["op"] == "component.add"
    ]
    assert summary["removed"] == 0, summary
    assert plan.in_sync, plan.ops[:10]
    assert plan.summary()["matchedBy"]["handle"] == 0  # identity never relies on a guessed handle

    # A person edits one attribute in the managed folder → exactly that update, nothing else.
    edited = copy.deepcopy(plan_document)
    pick = next(
        (
            (resource, key)
            for resource in edited["resource_changes"]
            for key, value in sorted((baseline.values.get(resource["address"]) or {}).items())
            if isinstance(value, int) and not isinstance(value, bool)
        ),
        None,
    )
    assert pick is not None, "the fixture has no numeric attribute to edit"
    resource, key = pick
    resource["change"]["after"][key] = 777
    after = reconcile(_import(edited, rules), head, edges, rules, baseline=baseline)
    assert [(op["op"], op.get("path"), op.get("value")) for op in after.ops] == [
        ("component.update", f"/overrides/{key}", 777)
    ]

    # Applied: the platform now holds 777, the merge base (last export) does not yet. The same
    # commit synced again is in sync, not the same edit re-applied (seen live, 9 Dec 2026).
    target = UUID(after.ops[0]["targetId"])
    applied = [
        replace(item, overrides={**item.overrides, key: 777}) if item.id == target else item for item in head
    ]
    again = reconcile(_import(edited, rules), applied, edges, rules, baseline=baseline)
    assert again.in_sync, again.ops
