"""Cost levers and scenarios: every lever moves the price, sweeps, tornado, range, ECS tasks."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from app.modules.cost.application.errors import CostInputError
from app.modules.cost.application.levers import (
    LEVERS,
    LeverKind,
    LeverSource,
    coerce,
    find_lever,
    get_path,
    levers_for,
    set_path,
)
from app.modules.cost.application.scenario import (
    GLOBAL,
    MAX_POINTS,
    ScenarioRequest,
    apply_scenario,
    run_scenario,
    sweep_values,
    tornado_bounds,
)
from app.modules.cost.application.scenario_changes import ScenarioChanges, resolve_changes
from app.modules.cost.application.usage import PROFILES
from app.modules.cost.domain.inputs import CostInput, ServiceSpec
from app.modules.cost.domain.value_objects import UsageProfileName
from app.modules.cost.ports.outbound import ArchitectureGraphDTO, GraphNodeDTO
from tests.unit.cost_factories import REGION, book, estimate, svc

GROWTH = PROFILES[UsageProfileName.GROWTH]


def _input(*services: ServiceSpec, **overrides: Any) -> CostInput:
    return CostInput(services=services, default_region=REGION, usage_overrides=overrides)


def _shop() -> CostInput:
    return _input(
        svc("web", "aws_instance", config={"instance_type": "t3.medium"}),
        svc("db", "aws_db_instance", config={"engine": "postgres", "instance_class": "db.t3.medium"}),
        svc("fn", "aws_lambda_function", config={"memory_size": 512}),
    )


# --- paths ----------------------------------------------------------------------------------------


def test_set_path_creates_nested_lists_and_keeps_the_original() -> None:
    original = {"instance_type": "t3.micro"}
    updated = set_path(original, "root_block_device.0.volume_size", 50)
    assert updated == {"instance_type": "t3.micro", "root_block_device": [{"volume_size": 50}]}
    assert original == {"instance_type": "t3.micro"}
    assert get_path(updated, "root_block_device.0.volume_size") == 50
    assert get_path(updated, "root_block_device.1.volume_size") is None


# --- every lever moves the price ------------------------------------------------------------------

_BASE_CONFIG: dict[str, dict[str, Any]] = {
    "aws_db_instance": {"engine": "postgres"},
    "aws_ecs_service": {"task_definition": "task"},
    "aws_lambda_function": {"memory_size": 1024},  # above the free tier, so compute is billed
}


def _moved_values(type_key: str, key: str) -> tuple[Any, Any]:
    service = svc("s", type_key, config=dict(_BASE_CONFIG.get(type_key, {})))
    state = next(
        s
        for s in levers_for(service, profile=GROWTH, usage_overrides={}, book=book(), region=REGION)
        if s.lever.key == key
    )
    if state.lever.kind == LeverKind.BOOL:
        return False, True
    if state.lever.kind == LeverKind.ENUM:
        values = state.ordered_values()
        return values[0], values[-1]
    values = sweep_values(state)
    return values[1], values[-1]


@pytest.mark.parametrize(
    ("type_key", "key"),
    [(type_key, lever.key) for type_key, levers in LEVERS.items() for lever in levers],
)
def test_every_lever_changes_the_total(type_key: str, key: str) -> None:
    low, high = _moved_values(type_key, key)
    services = [svc("s", type_key, config=dict(_BASE_CONFIG.get(type_key, {})))]
    if type_key == "aws_ecs_service":
        services.append(svc("task", "aws_ecs_task_definition", config={"cpu": "512", "memory": "1024"}))
    data = _input(*services)
    totals = {
        value: run_scenario(
            data, book(), ScenarioRequest(service_levers={"s": {key: value}})
        ).scenario.total_micros
        for value in (low, high)
    }
    assert totals[low] != totals[high], f"{type_key}.{key}: {low!r} and {high!r} price the same"


# --- ECS --------------------------------------------------------------------------------------------


def test_ecs_tasks_are_priced_on_the_task_definition_times_running_tasks() -> None:
    task = svc("task", "aws_ecs_task_definition", config={"cpu": "512", "memory": "1024"})
    alone = estimate(task).total_micros
    service = svc("svc", "aws_ecs_service", config={"desired_count": 3, "task_definition": "task"})
    running = estimate(task, service)
    assert running.total_micros == pytest.approx(alone * 3, rel=1e-6)
    assert not running.unpriced, "an ECS service is no longer unpriced"


# --- sweeps and bounds ------------------------------------------------------------------------------


def _state(service: ServiceSpec, key: str) -> Any:
    return next(
        s
        for s in levers_for(service, profile=GROWTH, usage_overrides={}, book=book(), region=REGION)
        if s.lever.key == key
    )


def test_enum_options_come_from_the_price_book_cheapest_first() -> None:
    state = _state(svc("db", "aws_db_instance", config={"engine": "postgres"}), "instance_class")
    prices = [option.unit_price for option in state.options]
    ordered = state.ordered_values()
    assert "db.t3.micro" in ordered and all(price is not None for price in prices)
    by_value = {option.value: option.unit_price for option in state.options}
    assert [by_value[v] for v in ordered] == sorted(by_value[v] for v in ordered)


def test_sweeps_include_the_current_value_and_stay_in_bounds() -> None:
    memory = _state(svc("fn", "aws_lambda_function", config={"memory_size": 1000}), "memory_size")
    values = sweep_values(memory)
    assert 1000 in values and len(values) <= MAX_POINTS
    assert min(values) >= 128 and max(values) <= 10_240

    requests = _state(svc("fn", "aws_lambda_function"), "requests_per_month")
    swept = sweep_values(requests)
    assert 5_000_000 in swept, "the growth profile's value is the current one"
    assert all(float(v) == float(f"{float(v):.2g}") for v in swept if v != 5_000_000), (
        "log sweeps are rounded"
    )


def test_tornado_bounds_per_kind() -> None:
    instance = svc("web", "aws_instance", config={"instance_type": "t3.medium"})
    low, high = tornado_bounds(_state(instance, "instance_type")) or (None, None)
    ordered = _state(instance, "instance_type").ordered_values()
    assert ordered.index(low) == ordered.index("t3.medium") - 1
    assert ordered.index(high) == ordered.index("t3.medium") + 1
    assert tornado_bounds(
        _state(svc("db", "aws_db_instance", config={"engine": "postgres"}), "multi_az")
    ) == (
        False,
        True,
    )
    assert tornado_bounds(_state(instance, "count")) == (0, 2)  # 1 instance: half (rounded) and 1.5x


# --- the scenario --------------------------------------------------------------------------------------


def test_scenario_breakdown_sensitivity_tornado_and_range() -> None:
    data = _shop()
    result = run_scenario(
        data,
        book(),
        ScenarioRequest(
            service_levers={"web": {"instance_type": "m5.large", "count": 2}},
            sensitivity=(("db", "instance_class"), (GLOBAL, "requests_per_month")),
            tornado=True,
            range=True,
        ),
    )
    assert result.scenario.total_micros > result.baseline.total_micros
    assert result.scenario.totals_by_service["web"] > 2 * result.baseline.totals_by_service["web"]

    db_curve, requests_curve = result.sensitivity
    current = next(p for p in db_curve.points if p.value == "db.t3.medium")
    assert current.total_micros == result.scenario.total_micros
    assert [p.total_micros for p in requests_curve.points] == sorted(
        p.total_micros for p in requests_curve.points
    )

    swings = [bar.swing for bar in result.tornado]
    assert swings == sorted(swings, reverse=True) and all(swings)
    assert not any(bar.service_id == "fn" and bar.lever == "requests_per_month" for bar in result.tornado), (
        "a service lever that only mirrors the workload value is not a separate bar"
    )

    assert result.range is not None
    assert result.range.low.total_micros < result.scenario.total_micros < result.range.high.total_micros


def test_global_levers_override_the_profile() -> None:
    data = _shop()
    busy = run_scenario(data, book(), ScenarioRequest(global_levers={"requests_per_month": 500_000_000}))
    assert busy.scenario.totals_by_service["fn"] > busy.baseline.totals_by_service["fn"]


# --- resolving client changes ---------------------------------------------------------------------------


def _graph(data: CostInput) -> ArchitectureGraphDTO:
    return ArchitectureGraphDTO(
        revision=4,
        nodes=tuple(
            GraphNodeDTO(
                id=s.id,
                handle=f"{s.id}-handle",
                name=s.name,
                kind=s.type_key,
                parent_id=None,
                owner_id=None,
                config=dict(s.config),
            )
            for s in data.services
        ),
        edges=(),
    )


def test_changes_split_into_proposal_ops_and_usage_assumptions() -> None:
    data = _shop()
    resolved = resolve_changes(
        _graph(data),
        data,
        ScenarioChanges(
            services={
                "web-handle": {"instance_type": "t4g.medium", "root_volume_size": 40, "count": 3},
                "fn": {"architecture": "arm64"},
            },
            global_={"egress_gb": 50},
        ),
    )
    ops = {(op["targetId"], op["path"]): op["value"] for op in resolved.config_ops}
    assert ops == {
        ("web", "/overrides/instance_type"): "t4g.medium",
        ("web", "/overrides/root_block_device"): [{"volume_size": 40}],
        ("fn", "/overrides/architectures"): ["arm64"],
    }
    assert resolved.usage_by_service == {"web": {"count": 3}}
    assert resolved.global_levers == {"egress_gb": 50.0}
    assert "web-handle" in resolved.title() or "Cost scenario" in resolved.title()


def test_unchanged_config_is_not_proposed() -> None:
    data = _shop()
    resolved = resolve_changes(
        _graph(data), data, ScenarioChanges(services={"web": {"instance_type": "t3.medium"}})
    )
    assert resolved.config_ops == []


@pytest.mark.parametrize(
    ("changes", "path"),
    [
        (ScenarioChanges(services={"nope": {"count": 1}}), "services.nope"),
        (ScenarioChanges(services={"web": {"colour": "red"}}), "services.web.colour"),
        (ScenarioChanges(services={"fn": {"memory_size": 64}}), "services.fn.memory_size"),
        (ScenarioChanges(services={"db": {"multi_az": "yes"}}), "services.db.multi_az"),
        (ScenarioChanges(global_={"vibes": 1}), "global.vibes"),
    ],
)
def test_invalid_changes_name_the_path(changes: ScenarioChanges, path: str) -> None:
    data = _shop()
    with pytest.raises(CostInputError) as caught:
        resolve_changes(_graph(data), data, changes)
    assert caught.value.paths == [path]


def test_coerce_types_and_text_storage() -> None:
    memory = find_lever("aws_ecs_task_definition", "memory")
    assert memory is not None and memory.source == LeverSource.CONFIG
    assert coerce(memory, "2048") == 2048
    data = _input(svc("task", "aws_ecs_task_definition", config={"cpu": "512", "memory": "1024"}))
    applied = apply_scenario(data, {"task": {"memory": 2048}}, {})
    assert applied.services[0].config["memory"] == "2048"
    assert Decimal(str(coerce(find_lever("aws_lambda_function", "avg_duration_ms"), 12.5))) == Decimal("12.5")
