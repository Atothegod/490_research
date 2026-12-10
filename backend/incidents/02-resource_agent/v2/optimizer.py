"""Exact snapshot allocation for an already validated set of candidates."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from fractions import Fraction
from logging import getLogger
from math import lcm
from time import monotonic

from ortools.sat.python import cp_model


PRIORITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
logger = getLogger(__name__)


@dataclass(frozen=True)
class Need:
    id: str
    incident_id: int
    quantity: int
    priority: str
    waiting_seconds: int
    cargo: bool = False


@dataclass(frozen=True)
class Candidate:
    need: Need
    stock_id: str
    warehouse_id: str
    seconds: int
    meters: int
    grams_per_unit: int | None = None


@dataclass(frozen=True)
class Vehicle:
    id: str
    warehouse_id: str
    capacity_grams: int
    stock_id: str | None = None


@dataclass
class Solution:
    status: str
    failed_stage: str | None = None
    objectives: dict = field(default_factory=dict)
    allocations: list = field(default_factory=list)


class UnprovenOptimum(Exception):
    def __init__(self, status, stage):
        self.status = status
        self.stage = stage


def _lock_fractional_objective(model, lock, stage, needs, fulfilled):
    """Represent large exact objectives as base-million digits to stay inside int64."""
    scale = lcm(*(need.quantity for need in needs))
    coefficients = [scale // need.quantity for need in needs]
    variables = [fulfilled[need.id] for need in needs]
    if scale * len(needs) <= cp_model.INT_MAX // 4:
        lock(stage, sum(c * v for c, v in zip(coefficients, variables)), maximize=True)
        return

    base = 1_000_000
    max_carry = sum(need.quantity for need in needs)
    carry = 0
    digits = []
    while any(coefficients):
        pieces = [divmod(coefficient, base) for coefficient in coefficients]
        digit = model.NewIntVar(0, base - 1, f"{stage}_digit_{len(digits)}")
        next_carry = model.NewIntVar(0, max_carry, f"{stage}_carry_{len(digits)}")
        model.Add(carry + sum(piece[1] * var for piece, var in zip(pieces, variables))
                  == digit + base * next_carry)
        coefficients = [piece[0] for piece in pieces]
        carry = next_carry
        digits.append(digit)
    for digit in (carry, *reversed(digits)):
        lock(stage, digit, maximize=True)


def _add_cargo_trip_constraints(model, candidates, cargo_groups, allocated, stock, stock_vars, vehicles):
    """Link cargo allocation to vehicle loads and record inventory used by each trip."""
    fleet, cargo_candidates = defaultdict(list), defaultdict(set)
    for (warehouse, _), rows in cargo_groups.items():
        cargo_candidates[warehouse].update(candidates[i].need for i, _ in rows
                                          if candidates[i].grams_per_unit is not None)
    for vehicle in vehicles:
        if vehicle.stock_id is None:
            fleet[vehicle.warehouse_id].append(vehicle)
            continue
        # A database row may represent several identical vehicles. At most one
        # per cargo unit could be used, even when inventory is much larger.
        cargo_units = sum(need.quantity for need in cargo_candidates[vehicle.warehouse_id])
        for index in range(min(stock[vehicle.stock_id], cargo_units)):
            fleet[vehicle.warehouse_id].append(replace(vehicle, id=f"{vehicle.id}:{index + 1}"))
    departures, loads_by_candidate = defaultdict(list), defaultdict(list)
    trips = []
    for (warehouse, _), rows in cargo_groups.items():
        for vehicle in fleet[warehouse]:
            loads = []
            trip = model.NewBoolVar(f"trip_{len(trips)}")
            for i, cap in rows:
                grams = candidates[i].grams_per_unit
                if grams is None or grams > vehicle.capacity_grams:
                    continue
                load = model.NewIntVar(0, min(cap, vehicle.capacity_grams // grams),
                                       f"load_{len(trips)}_{i}")
                loads.append((i, load, grams))
                loads_by_candidate[i].append(load)
            if not loads:
                continue
            model.Add(sum(load * grams for _, load, grams in loads) <= vehicle.capacity_grams * trip)
            model.Add(sum(load for _, load, _ in loads) >= trip)
            departures[vehicle.id].append(trip)
            if vehicle.stock_id is not None:
                stock_vars[vehicle.stock_id].append(trip)
            trips.append((vehicle, candidates[rows[0][0]], trip, loads))
        for i, _ in rows:
            model.Add(allocated[i] == sum(loads_by_candidate[i]))
    for vehicle_trips in departures.values():
        model.Add(sum(vehicle_trips) <= 1)
    return trips


def solve_allocation(needs, candidates, stock, vehicles, *, timeout_seconds=30, keep_feasible=False):
    if not candidates:
        objectives = {f"fulfillment_{p.lower()}": "0" for p in PRIORITIES}
        return Solution("OPTIMAL", objectives={
            **objectives, "waiting_preference": 0, "travel_seconds": 0, "travel_meters": 0,
        })

    model = cp_model.CpModel()
    stock_vars, need_vars, cargo_groups = defaultdict(list), defaultdict(list), defaultdict(list)
    variables, direct = [], []
    for i, option in enumerate(candidates):
        cap = min(stock[option.stock_id], option.need.quantity)
        allocated = model.NewIntVar(0, cap, f"allocated_{i}")
        variables.append(allocated)
        stock_vars[option.stock_id].append(allocated)
        need_vars[option.need.id].append(allocated)
        if option.need.cargo:
            cargo_groups[option.warehouse_id, option.need.incident_id].append((i, cap))
        else:
            direct.append((option, allocated))

    fulfilled = {}
    for need in needs:
        amount = model.NewIntVar(0, need.quantity, f"fulfilled_{need.id}")
        model.Add(amount == sum(need_vars[need.id]))
        fulfilled[need.id] = amount

    trips = _add_cargo_trip_constraints(model, candidates, cargo_groups, variables, stock, stock_vars, vehicles)
    for stock_id, amounts in stock_vars.items():
        model.Add(sum(amounts) <= stock[stock_id])

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    deadline = monotonic() + timeout_seconds

    def lock(stage, expression, maximize=False):
        if isinstance(expression, int):
            return expression
        time_left = deadline - monotonic()
        if time_left <= 0:
            raise UnprovenOptimum("UNKNOWN", stage)
        solver.parameters.max_time_in_seconds = time_left
        (model.Maximize if maximize else model.Minimize)(expression)
        try:
            status = solver.Solve(model)
        except RuntimeError:
            logger.exception("CP-SAT failed to solve %s", stage)
            raise UnprovenOptimum("ERROR", stage) from None
        if status != cp_model.OPTIMAL:
            raise UnprovenOptimum(solver.StatusName(status), stage)
        optimum = solver.Value(expression)
        model.Add(expression == optimum)
        return optimum

    objectives = {}
    try:
        for priority in PRIORITIES:
            group = [need for need in needs if need.priority == priority and need_vars[need.id]]
            if group:
                stage = f"fulfillment_{priority.lower()}"
                _lock_fractional_objective(model, lock, stage, group, fulfilled)
                objectives[stage] = str(sum(Fraction(solver.Value(fulfilled[n.id]), n.quantity)
                                            for n in group))
            else:
                objectives[f"fulfillment_{priority.lower()}"] = "0"
        objectives["waiting_preference"] = lock(
            "waiting_preference", sum(need.waiting_seconds * fulfilled[need.id] for need in needs),
            maximize=True,
        )
        for field_name, attribute in (("travel_seconds", "seconds"), ("travel_meters", "meters")):
            cost = sum(getattr(option, attribute) * amount for option, amount in direct)
            cost += sum(getattr(option, attribute) * used for _, option, used, _ in trips)
            objectives[field_name] = lock(field_name, cost)
    except UnprovenOptimum as exc:
        if not keep_feasible or exc.status != "FEASIBLE":
            return Solution(exc.status, exc.stage, objectives)
        result = Solution(exc.status, exc.stage, objectives)
    else:
        result = Solution("OPTIMAL", objectives=objectives)

    allocations = [(option, solver.Value(amount), None)
                   for option, amount in direct if solver.Value(amount)]
    allocations.extend((candidates[i], solver.Value(load), vehicle)
                       for vehicle, _, used, loads in trips if solver.Value(used)
                       for i, load, _ in loads if solver.Value(load))
    result.allocations = allocations
    return result
