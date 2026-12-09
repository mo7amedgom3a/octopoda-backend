"""What-if cost scenarios: turn levers, then see the breakdown, sensitivity, tornado and range.

Pure and synchronous like the engine: one ``PriceBook`` is loaded by the caller and every variant
is a ``run_estimate`` on a modified ``CostInput``. A small architecture prices in about a
millisecond, so a full scenario (baseline + scenario + up to 6 x 12 sensitivity points + 2 runs per
tornado lever + 2 range runs) stays well under a request budget.

* **breakdown**: baseline vs scenario estimates (per-service delta is computed by the API layer
  from ``totals_by_service``);
* **sensitivity**: total and the service's own cost at up to ``MAX_POINTS`` values of one lever,
  everything else held at the scenario;
* **tornado**: each lever alone at a lower and a higher value (neighbouring option, half/double,
  off/on), sorted by how far the total swings;
* **range**: every workload volume (requests, storage, egress, transfer) scaled by the low and
  high factors, config held at the scenario.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from app.modules.cost.application.engine import run_estimate
from app.modules.cost.application.levers import (
    GLOBAL_LEVERS,
    LeverKind,
    LeverState,
    apply_levers,
    global_levers,
    levers_for,
)
from app.modules.cost.application.usage import PROFILES, resolve_usage
from app.modules.cost.domain.estimate import CostEstimate
from app.modules.cost.domain.inputs import CostInput, ServiceSpec
from app.modules.cost.domain.repositories import PriceBook

MAX_SENSITIVITY = 6
MAX_POINTS = 12
#: Levers tried for the tornado (2 estimates each), the costliest services first.
TORNADO_CANDIDATES = 48
DEFAULT_TORNADO = 10
DEFAULT_RANGE = (Decimal("0.5"), Decimal(2))
GLOBAL = ""  # the service id of an estimate-wide lever
MIN_OPTIONS = 2


@dataclass(frozen=True, slots=True)
class ScenarioRequest:
    #: service id → lever key → value, already coerced (``levers.coerce``).
    service_levers: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    #: global lever key → value (estimate-wide usage overrides).
    global_levers: Mapping[str, Any] = field(default_factory=dict)
    #: ``(service id or "", lever key)`` to sweep.
    sensitivity: tuple[tuple[str, str], ...] = ()
    tornado: bool = False
    tornado_limit: int = DEFAULT_TORNADO
    range: bool = False
    range_factors: tuple[Decimal, Decimal] = DEFAULT_RANGE


@dataclass(frozen=True, slots=True)
class SensitivityPoint:
    value: Any
    total_micros: int
    service_micros: int


@dataclass(frozen=True, slots=True)
class Sensitivity:
    service_id: str
    lever: str
    current: Any
    points: tuple[SensitivityPoint, ...]


@dataclass(frozen=True, slots=True)
class TornadoBar:
    service_id: str
    lever: str
    label: str
    low_value: Any
    high_value: Any
    low_micros: int
    high_micros: int

    @property
    def swing(self) -> int:
        return abs(self.high_micros - self.low_micros)


@dataclass(frozen=True, slots=True)
class CostRange:
    low_factor: Decimal
    high_factor: Decimal
    low: CostEstimate
    high: CostEstimate


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    baseline: CostEstimate
    scenario: CostEstimate
    levers: dict[str, list[LeverState]]
    global_levers: list[LeverState]
    sensitivity: list[Sensitivity]
    tornado: list[TornadoBar]
    range: CostRange | None
    #: The priced services (with the scenario applied), for names and types.
    services: tuple[ServiceSpec, ...] = ()


# --- applying levers ----------------------------------------------------------------------------


def apply_scenario(
    base: CostInput, service_levers: Mapping[str, Mapping[str, Any]], globals_: Mapping[str, Any]
) -> CostInput:
    services = tuple(
        apply_levers(service, service_levers[service.id]) if service.id in service_levers else service
        for service in base.services
    )
    overrides = {**base.usage_overrides, **globals_}
    return replace(base, services=services, usage_overrides=overrides)


def _with_one(data: CostInput, service_id: str, key: str, value: Any) -> CostInput:
    if service_id == GLOBAL:
        return replace(data, usage_overrides={**data.usage_overrides, key: value})
    return apply_scenario(data, {service_id: {key: value}}, {})


# --- sweeps -------------------------------------------------------------------------------------


def _round(state: LeverState, value: float) -> Any:
    lever = state.lever
    step = float(lever.step) if lever.step else None
    if step:
        value = round(value / step) * step
    if lever.minimum is not None:
        value = max(value, float(lever.minimum))
    if lever.maximum is not None:
        value = min(value, float(lever.maximum))
    if lever.kind == LeverKind.INT or (step and step >= 1 and float(step).is_integer()):
        return round(value)
    return round(value, 6)


def _reference(state: LeverState) -> float:
    current = _num(state.current)
    if current > 0:
        return current
    default = _num(state.lever.default)
    return default if default > 0 else 1.0


def sweep_values(state: LeverState) -> list[Any]:
    """The values a sensitivity curve visits; always includes the current value."""
    lever = state.lever
    if lever.kind in {LeverKind.ENUM, LeverKind.BOOL}:
        values = state.ordered_values()
        if len(values) > MAX_POINTS:
            current_index = values.index(state.current) if state.current in values else len(values) // 2
            start = max(0, min(current_index - MAX_POINTS // 2, len(values) - MAX_POINTS))
            values = values[start : start + MAX_POINTS]
        return values
    ref = _reference(state)
    low_bound = float(lever.minimum) if lever.minimum is not None else 0.0
    high_bound = float(lever.maximum) if lever.maximum is not None else ref * 10
    if lever.log_scale:
        low = max(low_bound, ref / 10, 1e-6)
        high = min(high_bound, ref * 10)
        if high <= low:
            high = low * 10
        ratio = (high / low) ** (1 / (MAX_POINTS - 2))
        raw = [_nice(low * ratio**i) for i in range(MAX_POINTS - 1)]
    else:
        step = float(lever.step) if lever.step else 0.0
        high = min(high_bound, max(ref * 4, low_bound + 10 * step if step else ref * 4))
        low = low_bound
        raw = [low + (high - low) * i / (MAX_POINTS - 2) for i in range(MAX_POINTS - 1)]
    points = {_round(state, value) for value in raw}
    # The current value as it is (off-step values included), typed as the lever's kind: Fargate
    # stores memory as "1024".
    points.add(_typed(state, _num(state.current)) if state.current is not None else _round(state, ref))
    return sorted(points, key=_num)


def _typed(state: LeverState, value: float) -> Any:
    return round(value) if state.lever.kind == LeverKind.INT else value


def tornado_bounds(state: LeverState) -> tuple[Any, Any] | None:
    lever = state.lever
    if lever.kind == LeverKind.BOOL:
        return (False, True)
    if lever.kind == LeverKind.ENUM:
        values = state.ordered_values()
        if state.current not in values or len(values) < MIN_OPTIONS:
            return None
        index = values.index(state.current)
        return (values[max(0, index - 1)], values[min(len(values) - 1, index + 1)])
    current = _num(state.current)
    if current <= 0:
        return None
    if lever.log_scale or lever.volume:
        low, high = _round(state, current / 2), _round(state, current * 2)
    else:
        low, high = _round(state, current * 0.5), _round(state, current * 1.5)
    return (low, high) if low != high else None


def _nice(value: float) -> float:
    """Two significant figures (792,446 → 790,000), so a log sweep reads as round numbers."""
    if value <= 0:
        return value
    magnitude = 10.0 ** (math.floor(math.log10(value)) - 1)
    return float(round(value / magnitude) * magnitude)


def _inherited(state: LeverState) -> bool:
    """A service usage lever that only mirrors the estimate-wide value (same key, not set here)."""
    return (
        bool(state.service_id)
        and not state.is_set
        and any(state.lever.path == lever.path for lever in GLOBAL_LEVERS)
    )


def _num(value: Any) -> float:
    if isinstance(value, bool):
        return float(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


# --- range --------------------------------------------------------------------------------------


_VOLUME_KEYS = frozenset(lever.path for levers in (GLOBAL_LEVERS,) for lever in levers if lever.volume) | {
    "s3_requests_per_month",
    "processed_gb",
    "io_requests_per_month",
    "model_calls_per_month",
}


def _scaled(data: CostInput, factor: Decimal) -> CostInput:
    profile = PROFILES[data.profile]
    resolved = resolve_usage(profile, data.usage_overrides, {}).values
    overrides = dict(data.usage_overrides)
    for lever in GLOBAL_LEVERS:
        overrides[lever.path] = Decimal(str(resolved[lever.path])) * factor
    services = tuple(
        replace(
            service,
            usage={
                key: (Decimal(str(value)) * factor if key in _VOLUME_KEYS and _num(value) else value)
                for key, value in service.usage.items()
            },
        )
        for service in data.services
    )
    connections = tuple(
        replace(c, gb_per_month=c.gb_per_month * factor) if c.gb_per_month is not None else c
        for c in data.connections
    )
    return replace(data, services=services, usage_overrides=overrides, connections=connections)


# --- the scenario -------------------------------------------------------------------------------


def _states(data: CostInput, book: PriceBook) -> dict[str, list[LeverState]]:
    profile = PROFILES[data.profile]
    return {
        service.id: states
        for service in data.services
        if (
            states := levers_for(
                service,
                profile=profile,
                usage_overrides=data.usage_overrides,
                book=book,
                region=service.region or data.default_region,
            )
        )
    }


def _find(
    states: Mapping[str, list[LeverState]], globals_: Iterable[LeverState], service_id: str, key: str
) -> LeverState | None:
    pool = globals_ if service_id == GLOBAL else states.get(service_id, ())
    return next((state for state in pool if state.lever.key == key), None)


def run_scenario(base: CostInput, book: PriceBook, request: ScenarioRequest) -> ScenarioResult:
    baseline = run_estimate(base, book)
    data = apply_scenario(base, request.service_levers, request.global_levers)
    scenario = run_estimate(data, book) if (request.service_levers or request.global_levers) else baseline
    states = _states(data, book)
    globals_ = global_levers(PROFILES[data.profile], data.usage_overrides)

    sensitivity: list[Sensitivity] = []
    for service_id, key in request.sensitivity[:MAX_SENSITIVITY]:
        state = _find(states, globals_, service_id, key)
        if state is None:
            continue
        points = []
        for value in sweep_values(state):
            result = run_estimate(_with_one(data, service_id, key, value), book)
            points.append(
                SensitivityPoint(value, result.total_micros, result.totals_by_service.get(service_id, 0))
            )
        sensitivity.append(Sensitivity(service_id, key, state.current, tuple(points)))

    tornado: list[TornadoBar] = []
    if request.tornado:
        ranked = sorted(states.items(), key=lambda item: -scenario.totals_by_service.get(item[0], 0))
        candidates = [*globals_, *(s for _, group in ranked for s in group if not _inherited(s))]
        for state in candidates[:TORNADO_CANDIDATES]:
            bounds = tornado_bounds(state)
            if bounds is None:
                continue
            low, high = (
                run_estimate(_with_one(data, state.service_id, state.lever.key, value), book).total_micros
                for value in bounds
            )
            tornado.append(
                TornadoBar(
                    state.service_id, state.lever.key, state.lever.label, bounds[0], bounds[1], low, high
                )
            )
        tornado = [bar for bar in sorted(tornado, key=lambda bar: -bar.swing) if bar.swing][
            : max(1, request.tornado_limit)
        ]

    cost_range = None
    if request.range:
        low_factor, high_factor = request.range_factors
        cost_range = CostRange(
            low_factor,
            high_factor,
            run_estimate(_scaled(data, low_factor), book),
            run_estimate(_scaled(data, high_factor), book),
        )

    return ScenarioResult(
        baseline=baseline,
        scenario=scenario,
        levers=states,
        global_levers=globals_,
        sensitivity=sensitivity,
        tornado=tornado,
        range=cost_range,
        services=data.services,
    )


__all__ = [
    "GLOBAL",
    "MAX_POINTS",
    "MAX_SENSITIVITY",
    "CostRange",
    "ScenarioRequest",
    "ScenarioResult",
    "Sensitivity",
    "SensitivityPoint",
    "TornadoBar",
    "apply_scenario",
    "run_scenario",
    "sweep_values",
    "tornado_bounds",
]
