"""Shared fixture, routing, and KPI logic for the allocation experiments."""
import csv
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import math
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from time import perf_counter

HERE = Path(__file__).resolve().parent
# Load the solver without importing v2's Django service entry point.
solver_path = HERE.parent / "backend" / "incidents" / "02-resource_agent" / "v2" / "optimizer.py"
solver_spec = spec_from_file_location("_resource_agent_optimizer", solver_path)
optimizer = module_from_spec(solver_spec)
sys.modules[solver_spec.name] = optimizer
solver_spec.loader.exec_module(optimizer)


def read_csv(name):
    with (HERE / "data_ssot" / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@dataclass(frozen=True)
class Incident:
    id: int
    lat: float
    lon: float
    resource_type: str
    unit: str
    quantity: int
    priority: str
    waiting_seconds: int
    vulnerable: bool
    closed_depot: str | None
    tambon: str
    amphoe: str
    province: str


def make_fixture(seed=490, records=100_000):
    depots = {row["depot_id"]: row for row in read_csv("depots.csv")}
    resources = {row["resource_id"]: row for row in read_csv("resources.csv")}
    stock = {key: int(row["quantity"]) for key, row in resources.items()}
    types = sorted({(row["resource_type"], row["unit"], row["cargo"] == "1")
                    for row in resources.values()})
    anchors = read_csv("hatyai_anchors.csv")
    rng = random.Random(seed)
    incidents = []
    for index in range(records):
        anchor = rng.choice(anchors)
        kind, unit, cargo = rng.choice(types)
        incidents.append(Incident(
            index + 1, float(anchor["lat"]), float(anchor["lon"]), kind, unit,
            rng.choice((1, 2, 4)) if cargo else 1,
            rng.choices(optimizer.PRIORITIES, weights=(2, 3, 4, 1))[0],
            rng.randrange(0, 1200), rng.random() < 0.25,
            rng.choice(sorted(depots)) if rng.random() < 0.10 else None,
            anchor["tambon"], anchor["amphoe"], anchor["province"],
        ))
    return incidents, depots, resources, stock


def route_cost(lat, lon, depot):
    """Deterministic road proxy at 35 km/h with a fixed detour factor."""
    other_lat, other_lon = float(depot["lat"]), float(depot["lon"])
    a = (math.sin(math.radians(other_lat - lat) / 2) ** 2
         + math.cos(math.radians(lat)) * math.cos(math.radians(other_lat))
         * math.sin(math.radians(other_lon - lon) / 2) ** 2)
    meters = round(2 * 6_371_000 * math.asin(math.sqrt(a)) * 1.35)
    return round(meters * 3.6 / 35), meters


def prepare(fixture, active_count, shortlist=None):
    incidents, depots, resources, stock = fixture
    if not 1 <= active_count <= len(incidents):
        raise ValueError("active_count must fit inside the fixture")
    if shortlist is not None and shortlist < 1:
        raise ValueError("shortlist must be positive")

    # Simulate scanning history to find the current planning window.
    first_id = len(incidents) - active_count + 1
    active = {case.id: case for case in incidents if case.id >= first_id}
    by_type = defaultdict(list)
    vehicles = []
    for key, row in resources.items():
        by_type[row["resource_type"], row["unit"]].append(row)
        if row["payload_kg"]:
            vehicles.append(optimizer.Vehicle(key, row["depot_id"],
                                              int(row["payload_kg"]) * 1000, key))

    needs, candidates = [], []
    examined_pairs = 0
    for case in active.values():
        matching = by_type[case.resource_type, case.unit]
        need = optimizer.Need(str(case.id), case.id, case.quantity, case.priority,
                              case.waiting_seconds, matching[0]["cargo"] == "1")
        needs.append(need)
        eligible = []
        for row in matching:
            depot_id = row["depot_id"]
            examined_pairs += 1
            if depot_id == case.closed_depot or not stock[row["resource_id"]]:
                continue
            eligible.append(row)
        if shortlist is not None:
            def approximate_distance(depot_id):
                depot = depots[depot_id]
                return ((case.lat - float(depot["lat"])) ** 2
                        + (case.lon - float(depot["lon"])) ** 2, depot_id)

            nearest = sorted({row["depot_id"] for row in eligible}, key=approximate_distance)
            selected = set(nearest[:shortlist])
            eligible = [row for row in eligible if row["depot_id"] in selected]

        options = []
        for row in eligible:
            depot_id = row["depot_id"]
            seconds, meters = route_cost(case.lat, case.lon, depots[depot_id])
            weight = int(row["weight_kg"]) * 1000 if row["weight_kg"] else None
            options.append(optimizer.Candidate(need, row["resource_id"], depot_id,
                                               seconds, meters, weight))
        options.sort(key=lambda option: (option.seconds, option.stock_id))
        candidates.extend(options)
    return active, needs, candidates, stock, vehicles, examined_pairs


def greedy(needs, candidates, stock, vehicles):
    """Assign nearest first in priority order, reserving trucks per cargo line."""
    remaining = stock.copy()
    by_need = defaultdict(list)
    by_depot = defaultdict(list)
    for option in candidates:
        by_need[option.need.id].append(option)
    for vehicle in vehicles:
        by_depot[vehicle.warehouse_id].append(vehicle)
    allocations = []
    for need in sorted(needs, key=lambda item: (optimizer.PRIORITIES.index(item.priority),
                                                -item.waiting_seconds, item.incident_id)):
        missing = need.quantity
        for option in by_need[need.id]:
            available = min(missing, remaining[option.stock_id])
            if need.cargo:
                for vehicle in by_depot[option.warehouse_id]:
                    while available and remaining[vehicle.stock_id]:
                        quantity = min(available, vehicle.capacity_grams // option.grams_per_unit)
                        if not quantity:
                            break
                        remaining[vehicle.stock_id] -= 1
                        trip = optimizer.Vehicle(
                            f"{vehicle.id}:{remaining[vehicle.stock_id] + 1}",
                            vehicle.warehouse_id, vehicle.capacity_grams, vehicle.stock_id,
                        )
                        allocations.append((option, quantity, trip))
                        available -= quantity
                        missing -= quantity
                        remaining[option.stock_id] -= quantity
            elif available:
                allocations.append((option, available, None))
                remaining[option.stock_id] -= available
                missing -= available
            if not missing:
                break
    return optimizer.Solution("GREEDY", allocations=allocations)


def evaluate(result, active, needs, candidates, stock, vehicles, sla_seconds=1800):
    """Check the plan independently and score service against the same demand."""
    valid_options = set(candidates)
    fleet = {vehicle.stock_id: vehicle for vehicle in vehicles}
    used, delivered, on_time, loads = Counter(), Counter(), Counter(), Counter()
    trips, errors, travel = {}, [], []
    for option, quantity, vehicle in result.allocations:
        case = active[option.need.incident_id]
        if option not in valid_options or option.warehouse_id == case.closed_depot or quantity <= 0:
            errors.append("invalid route, candidate, or quantity")
        used[option.stock_id] += quantity
        delivered[case.id] += quantity
        if case.waiting_seconds + option.seconds <= sla_seconds:
            on_time[case.id] += quantity
        if option.need.cargo and vehicle and option.grams_per_unit:
            template = fleet.get(vehicle.stock_id)
            trip = (vehicle.stock_id, vehicle.warehouse_id, case.id, vehicle.capacity_grams)
            if (not template or vehicle.warehouse_id != option.warehouse_id
                    or template.warehouse_id != vehicle.warehouse_id
                    or template.capacity_grams != vehicle.capacity_grams):
                errors.append("invalid cargo vehicle")
            if vehicle.id not in trips:
                trips[vehicle.id] = trip
                used[vehicle.stock_id] += 1
                travel.append(option.seconds)
            elif trips[vehicle.id] != trip:
                errors.append("vehicle assigned to multiple trips")
            loads[vehicle.id] += option.grams_per_unit * quantity
        elif option.need.cargo or vehicle:
            errors.append("cargo assignment inconsistent")
        else:
            travel.extend([option.seconds] * quantity)
    errors.extend("stock exceeded" for key, amount in used.items() if amount > stock.get(key, 0))
    errors.extend("payload exceeded" for trip, load in loads.items() if load > trips[trip][3])
    errors.extend("demand exceeded" for need in needs if delivered[need.incident_id] > need.quantity)

    groups = defaultdict(lambda: [0, 0])
    for case in active.values():
        totals = groups[case.resource_type, case.unit]
        totals[0] += case.quantity
        totals[1] += max(0, case.quantity - delivered[case.id])

    def coverage(cases):
        cases = list(cases)
        return round(100 * mean(on_time[c.id] >= c.quantity for c in cases), 1) if cases else None

    fingerprint = sorted((option.need.id, option.stock_id, quantity, vehicle.id if vehicle else "")
                         for option, quantity, vehicle in result.allocations)
    valid_draft = result.status in {"OPTIMAL", "GREEDY"} and not errors
    return {
        "valid_draft": valid_draft,
        "violations": len(errors),
        "critical_coverage_30min_pct": (coverage(c for c in active.values() if c.priority == "CRITICAL")
                                        if valid_draft else None),
        "vulnerable_coverage_30min_pct": (coverage(c for c in active.values() if c.vulnerable)
                                          if valid_draft else None),
        "unmet_by_type": {f"{kind} ({unit})": {"required": total, "unmet": gap,
                                                "unmet_pct": round(100 * gap / total, 1)}
                          for (kind, unit), (total, gap) in sorted(groups.items())} if valid_draft else None,
        "mean_travel_min_per_trip": round(mean(travel) / 60, 2) if valid_draft and travel else None,
        "allocation_hash": hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest()[:12] if valid_draft else None,
    }


def run(fixture, active_count, algorithm, shortlist=None, solve_budget_s=30):
    start = perf_counter()
    active, needs, candidates, stock, vehicles, examined = prepare(fixture, active_count, shortlist)
    prepare_done = perf_counter()
    if algorithm == "greedy":
        result = greedy(needs, candidates, stock, vehicles)
    elif algorithm == "cp_sat":
        result = optimizer.solve_allocation(needs, candidates, stock, vehicles,
                                            timeout_seconds=solve_budget_s)
    else:
        raise ValueError(f"Unknown algorithm: {algorithm}")
    solve_done = perf_counter()
    report = evaluate(result, active, needs, candidates, stock, vehicles)
    return {
        "history_rows": len(fixture[0]), "active_cases": len(active), "algorithm": algorithm,
        "shortlist": shortlist, "examined_pairs": examined, "candidate_pairs": len(candidates),
        "status": result.status, "failed_stage": result.failed_stage,
        "prepare_ms": round(1000 * (prepare_done - start), 2),
        "allocate_ms": round(1000 * (solve_done - prepare_done), 2),
        "simulation_ms": round(1000 * (perf_counter() - start), 2), **report,
    }
