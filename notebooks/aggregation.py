"""Area allocation followed by incident-level dispatch within inventory quotas."""
from collections import Counter, defaultdict
from dataclasses import replace
from statistics import mean
from time import perf_counter

from benchmark import evaluate, greedy, optimizer, prepare


def area(case, grain):
    district = (case.province, case.amphoe)
    return (*district, case.tambon) if grain == "tambon" else district


def aggregate(cases, grain):
    groups = defaultdict(list)
    for case in cases:
        key = (area(case, grain), case.resource_type, case.unit, case.priority,
               case.vulnerable, case.closed_depot)
        groups[key].append(case)
    return [
        replace(members[0], id=index, quantity=sum(case.quantity for case in members),
                lat=mean(case.lat for case in members), lon=mean(case.lon for case in members),
                waiting_seconds=round(mean(case.waiting_seconds for case in members)))
        for index, members in enumerate(groups.values(), 1)
    ]


def area_quotas(solution, groups, grain):
    quotas = defaultdict(Counter)
    reserved_trips = set()
    for option, quantity, vehicle in solution.allocations:
        destination = area(groups[option.need.incident_id], grain)
        quota = quotas[destination]
        quota[option.stock_id] += quantity
        if vehicle and vehicle.id not in reserved_trips:
            quota[vehicle.stock_id] += 1
            reserved_trips.add(vehicle.id)
    return quotas


def run_grouped(fixture, active_count, grain, solve_budget_s=5):
    if grain not in {"incident", "tambon", "amphoe"}:
        raise ValueError(f"Unknown grain: {grain}")
    start = perf_counter()
    incidents, depots, resources, stock = fixture
    if not 1 <= active_count <= len(incidents):
        raise ValueError("active_count must fit inside the fixture")
    first_id = len(incidents) - active_count + 1
    cases = [case for case in incidents if case.id >= first_id]
    planning_cases = cases if grain == "incident" else aggregate(cases, grain)
    # prepare selects the entire window here, including IDs inherited from history.
    group_data = (planning_cases, depots, resources, stock)
    groups, needs, candidates, _, vehicles, _ = prepare(group_data, len(planning_cases))
    ready = perf_counter()
    solution = optimizer.solve_allocation(needs, candidates, stock, vehicles,
                                          timeout_seconds=solve_budget_s)
    solved = perf_counter()
    projection_pairs = 0
    quota_left = None
    if grain == "incident":
        quality = evaluate(solution, groups, needs, candidates, stock, vehicles)
    elif solution.status == "OPTIMAL":
        quotas = area_quotas(solution, groups, grain)
        by_area = defaultdict(list)
        for case in cases:
            by_area[area(case, grain)].append(case)
        all_needs, all_candidates, allocations = [], [], []
        for index, (destination, members) in enumerate(by_area.items()):
            quota = {key: quotas[destination][key] for key in stock}
            _, local_needs, options, _, local_fleet, _ = prepare(
                (members, depots, resources, quota), len(members),
            )
            local = greedy(local_needs, options, quota, local_fleet)
            for option, quantity, vehicle in local.allocations:
                if vehicle:
                    vehicle = replace(vehicle, id=f"{index}:{vehicle.id}")
                allocations.append((option, quantity, vehicle))
            all_needs.extend(local_needs)
            all_candidates.extend(options)
        projection_pairs = len(all_candidates)
        used = Counter()
        trips = {}
        for option, quantity, vehicle in allocations:
            used[option.stock_id] += quantity
            if vehicle:
                trips[vehicle.id] = vehicle.stock_id
        used.update(trips.values())
        assigned = sum(quotas.values(), Counter())
        quota_left = {key: amount - used[key] for key, amount in assigned.items()
                      if amount > used[key]}
        quality = evaluate(optimizer.Solution("GREEDY", allocations=allocations),
                           {case.id: case for case in cases}, all_needs,
                           all_candidates, stock, vehicles)
    else:
        quality = evaluate(solution, {}, [], [], stock, vehicles)
    return {
        "grain": grain, "history_rows": len(incidents), "active_cases": len(cases),
        "areas": len({area(case, grain) for case in cases}) if grain != "incident" else None,
        "planning_demands": len(planning_cases), "solver_pairs": len(candidates),
        "projection_pairs": projection_pairs, "status": solution.status,
        "failed_stage": solution.failed_stage, "unused_quota_by_stock": quota_left,
        "preprocess_ms": round(1000 * (ready - start), 2),
        "allocation_ms": round(1000 * (solved - ready), 2),
        "total_ms": round(1000 * (perf_counter() - start), 2),
        **quality,
    }
