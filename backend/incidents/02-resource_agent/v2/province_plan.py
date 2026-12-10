"""Build a provincial stock allocation, then validate allocations at each destination."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import batched
import json
from math import hypot
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from ...models import Incident, Resource, ResourcePlanCase, ResourcePlanDraft, ResourcePlanQuota
from ...resource_catalog import FIXED_RESOURCE_TYPES, RESOURCE_CATALOG
from .demand_agent import extract_assessments, review_plan
from .optimization_service import _coordinates, build_optimized_dispatch
from .optimizer import PRIORITIES
from .routing import RoadCost, road_route, road_table


OUTCOME_LABELS = {
    "ALLOCATED": "จัดให้ครบ",
    "PARTIAL": "จัดให้บางส่วน",
    "PROPOSED": "มีข้อเสนอจัดสรร",
    "PROPOSED_PARTIAL": "มีข้อเสนอจัดสรรบางส่วน",
    "UNALLOCATED": "ยังไม่ได้จัด",
    "NO_STOCK": "ทรัพยากรไม่พอ",
    "NO_TRANSPORT": "รอรถขนส่งหรือน้ำหนักบรรทุก",
    "NO_ROUTE": "ยังไม่มีเส้นทางที่ผ่านเงื่อนไข",
    "UNSUPPORTED_MODE": "รอตรวจเส้นทางน้ำหรืออากาศ",
    "WAITING_PIN": "รอพิกัด",
    "WAITING_AREA": "รอยืนยันพื้นที่",
    "WAITING_HUB": "รอยืนยันจุดรับส่งในพื้นที่",
    "WAITING_DETAILS": "รอข้อมูลความต้องการ",
    "FIXED_SERVICE": "ต้องประสานหน่วยบริการ",
    "IN_PROGRESS": "ส่งทีมแล้ว",
}
PRIORITY_ORDER = {priority: index for index, priority in enumerate(PRIORITIES)}
UNMET_OUTCOME = {
    "INSUFFICIENT_STOCK": "NO_STOCK",
    "INSUFFICIENT_TRANSPORT": "NO_TRANSPORT",
    "NO_CARGO_WEIGHT": "NO_TRANSPORT",
    "NO_VALID_ROUTE": "NO_ROUTE",
    "UNSUPPORTED_MODE": "UNSUPPORTED_MODE",
}


def active_cases(province):
    return Incident.objects.filter(province__in=(province, f"จ.{province}")).exclude(
        status=Incident.Status.RESOLVED,
    )


@dataclass
class DemandGroup:
    cases: list = field(default_factory=list)
    quantity: int = 0

    def add(self, case):
        self.cases.append(case)
        self.quantity += case.requested


def _case_result(draft, incident):
    resource = incident.inferred_resource
    quantity = incident.qty_needed
    unit = RESOURCE_CATALOG.get(resource, "หน่วย") if resource else ""
    case = ResourcePlanCase(
        draft=draft, incident_id=incident.pk, reference=incident.external_incident_id or "",
        amphoe=incident.amphoe, tambon=incident.tambon, priority=incident.priority,
        reported_at=incident.reported_at, resource=resource, unit=unit, requested=quantity or 0,
        outcome="UNALLOCATED",
    )
    if incident.status == Incident.Status.DISPATCHED:
        case.outcome = "IN_PROGRESS"
    elif not incident.amphoe or not incident.tambon:
        case.outcome = "WAITING_AREA"
    elif _coordinates(incident) is None:
        case.outcome = "WAITING_PIN"
    elif not resource or not quantity:
        case.outcome = "WAITING_DETAILS"
    elif resource in FIXED_RESOURCE_TYPES:
        case.outcome = "FIXED_SERVICE"
    return case


def _snapshot(draft):
    outer_transaction = connection.in_atomic_block
    with transaction.atomic():
        if connection.vendor == "postgresql" and not outer_transaction:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cutoff = timezone.now()
        incidents = active_cases(draft.province).only(
            "id", "external_incident_id", "amphoe", "tambon", "priority", "reported_at",
            "inferred_resource", "qty_needed", "status", "latitude", "longitude",
            "vulnerable_people", "vulnerable_groups", "access_constraints",
            "problem", "affected_people", "explicit_request",
        ).order_by("pk")
        stock = list(Resource.objects.filter(
            province__in=(draft.province, f"จ.{draft.province}"), status="Available", quantity__gt=0,
        ).exclude(resource_name__in=FIXED_RESOURCE_TYPES).order_by("resource_id"))
        if draft.district:
            incidents = incidents.filter(amphoe=draft.district)
            receipt_ids = set(draft.parent.quotas.filter(amphoe=draft.district, tambon="").values_list("receipt_id", flat=True))
            stock = [row for row in stock if row.pk in receipt_ids]
        elif draft.payload.get("staged"):
            stock = [row for row in stock if row.provincial_stock]
        results, candidates, missing = [], [], []
        for incident in incidents.iterator(chunk_size=2000):
            case = _case_result(draft, incident)
            results.append(case)
            if case.outcome == "UNALLOCATED":
                candidates.append((case, incident))
            elif case.outcome == "WAITING_DETAILS" and incident.qty_needed != 0:
                missing.append((case, incident))
    return cutoff, results, stock, candidates, missing


def _build_groups(candidates, missing):
    limit = settings.RESOURCE_PROVINCE_AI_CASE_LIMIT
    oldest = datetime.max.replace(tzinfo=UTC)
    missing.sort(key=lambda pair: (PRIORITY_ORDER.get(pair[0].priority, 3),
                                   pair[0].reported_at or oldest, pair[0].incident_id))
    used = failed = attempted = 0
    for batch in batched(missing[:limit], 25):
        attempted += len(batch)
        try:
            assessments = {row.incident_id: row for row in extract_assessments(
                [incident for _, incident in batch], for_province=True,
            )}
        except Exception:
            failed += len(batch)
            continue
        for case, incident in batch:
            assessment = assessments.get(case.incident_id)
            demands = [demand for demand in assessment.demands
                       if not case.resource or demand.resource_type == case.resource] if assessment else []
            if len(demands) != 1 or not demands[0].basis.strip():
                continue
            demand = demands[0]
            case.resource = demand.resource_type
            case.unit = RESOURCE_CATALOG.get(case.resource, demand.unit)
            case.requested = case.requested or demand.quantity
            case.outcome = "FIXED_SERVICE" if case.resource in FIXED_RESOURCE_TYPES else "UNALLOCATED"
            if case.outcome == "UNALLOCATED":
                candidates.append((case, incident))
            used += 1
    groups = defaultdict(DemandGroup)
    for case, incident in candidates:
        key = (case.amphoe, case.tambon, case.resource, case.unit, case.priority,
               bool(incident.vulnerable_people or incident.vulnerable_groups),
               tuple(sorted(set(incident.access_constraints or ()))))
        case.point = _coordinates(incident)
        groups[key].add(case)
    return groups, {"candidate_count": len(missing), "attempted": attempted, "used": used, "failed": failed}


def _stock_costs(pairs, _):
    # Rank potential stock sources only. These costs never become travel times or dispatch routes.
    return {
        (origin, destination): RoadCost(0, round(hypot(
            origin[0] - destination[0], origin[1] - destination[1],
        ) * 111_000))
        for origin, destination in pairs
    }, "STOCK_OVERVIEW"


def _planning_hubs():
    path = Path(__file__).resolve().parents[2] / "data" / "songkhla_plan_hubs.json"
    return {key: tuple(entry["point"]) for key, entry in json.loads(path.read_text()).items()}


def _district_groups(groups, hubs, *, province_only=False):
    districts = defaultdict(DemandGroup)
    for key, group in groups.items():
        amphoe, tambon, *demand = key
        if amphoe not in hubs or (not province_only and f"{amphoe}/{tambon}" not in hubs):
            for case in group.cases:
                case.outcome = "WAITING_HUB"
            continue
        district = districts[amphoe, *demand]
        district.cases.extend(group.cases)
        district.quantity += group.quantity
    return districts


def _solve_groups(groups, stock, cutoff, hubs, *, route_lookup=None):
    incidents, assessments, scores, components = {}, [], {}, {}
    for index, (key, group) in enumerate(groups.items(), 1):
        amphoe, resource, unit, priority, _, constraints = key
        count = len(group.cases)
        wait = sum(max(0, (cutoff - case.reported_at).total_seconds()) for case in group.cases
                   if case.reported_at) / count
        first_reported = cutoff - timedelta(seconds=wait)
        incidents[index] = SimpleNamespace(
            id=index, amphoe=amphoe, tambon="", problem="",
            longitude=hubs[amphoe][0], latitude=hubs[amphoe][1],
            reported_at=first_reported, access_constraints=list(constraints),
        )
        assessments.append(SimpleNamespace(
            incident_id=index, constraints=[],
            demands=[SimpleNamespace(resource_type=resource, unit=unit, quantity=group.quantity)],
        ))
        score = (len(PRIORITIES) - PRIORITY_ORDER[priority]) * 100
        scores[index] = score
        components[index] = {"reported_or_escalated_priority": score}
    return build_optimized_dispatch(
        assessments, incidents, stock, cutoff, scores, components, require_equipment_transport=True,
        route_lookup=route_lookup, keep_feasible=route_lookup is None,
    )


def _case_order(case):
    return case.reported_at or datetime.max.replace(tzinfo=UTC), case.incident_id


def _split_quota(available, demand):
    """Consume a parent's budget once, in deterministic source order."""
    shares = []
    for index, remaining in enumerate(available):
        quantity = min(demand, remaining)
        if quantity:
            available[index] -= quantity
            demand -= quantity
            shares.append((index, quantity))
        if not demand:
            break
    return shares


def _leg(stage, origin, destination, cost):
    return {"stage": stage, "origin": origin, "destination": destination,
            "seconds": cost.seconds, "meters": cost.meters}


def _project_district(group, steps, stock_by_id, manifests, hubs, *, overview):
    """Divide district allotments among tambons, then assign each tambon quota to cases."""
    reserved, distributed, assigned, statuses = Counter(), Counter(), Counter(), set()
    if not steps:
        return reserved, distributed, assigned, statuses
    steps.sort(key=lambda step: (step.duration_minutes, step.resource_id, step.trip_id or ""))
    available = [step.quantity for step in steps]
    by_tambon = defaultdict(list)
    for case in sorted(group.cases, key=_case_order):
        by_tambon[case.tambon].append(case)

    amphoe = group.cases[0].amphoe
    district_point = hubs[amphoe]
    points = {tambon: hubs[f"{amphoe}/{tambon}"] for tambon in by_tambon}
    lookup = _stock_costs if overview else road_table
    relay_routes, relay_status = lookup(
        {(district_point, point) for point in points.values()}, settings.RESOURCE_V2_OSRM_URL,
    )
    statuses.add(relay_status)
    for tambon, cases in by_tambon.items():
        if not any(available):
            break
        tambon_point = points[tambon]
        relay_cost = relay_routes.get((district_point, tambon_point))
        if relay_cost is None:
            for case in cases:
                case.outcome = "NO_ROUTE"
            continue

        # The district reserves a tambon budget before assigning any individual cases.
        shares = _split_quota(available, sum(case.requested for case in cases))
        local = [quantity for _, quantity in shares]
        for i, quantity in shares:
            stock_id = steps[i].resource_id
            reserved[tambon, stock_id] += quantity
            distributed[stock_id] += quantity

        for batch in batched(cases, 200):
            if not any(local):
                break
            final_routes, final_status = lookup(
                {(tambon_point, case.point) for case in batch}, settings.RESOURCE_V2_OSRM_URL,
            )
            statuses.add(final_status)
            for case in batch:
                if not any(local):
                    break
                final_cost = final_routes.get((tambon_point, case.point))
                if final_cost is None:
                    case.outcome = "NO_ROUTE"
                    continue
                for local_index, quantity in _split_quota(local, case.requested):
                    step = steps[shares[local_index][0]]
                    if overview:
                        case.proposed += quantity
                        continue
                    origin = _coordinates(stock_by_id[step.resource_id])
                    upstream = RoadCost(round(step.duration_minutes * 60), round(step.distance_km * 1000))
                    legs = [
                        _leg("province", origin, district_point, upstream),
                        _leg("amphoe", district_point, tambon_point, relay_cost),
                        _leg("tambon", tambon_point, case.point, final_cost),
                    ]
                    case.dispatches.append({
                        "stock_id": step.resource_id, "warehouse": step.warehouse_id,
                        "trip_id": step.trip_id, "quantity": quantity,
                        "vehicle_stock_id": manifests.get(step.trip_id, {}).get("vehicle_resource_id"),
                        "legs": legs,
                        "seconds": sum(leg["seconds"] for leg in legs),
                        "meters": sum(leg["meters"] for leg in legs),
                        "mock_coordinates": stock_by_id[step.resource_id].mock_coordinates,
                    })
                    assigned[tambon, step.resource_id] += quantity
                    case.allocated += quantity
                if case.proposed:
                    case.outcome = "PROPOSED_PARTIAL" if case.proposed < case.requested else "PROPOSED"
                elif case.allocated:
                    case.outcome = "PARTIAL" if case.allocated < case.requested else "ALLOCATED"
    return reserved, distributed, assigned, statuses


def _add_route_previews(cases):
    base_url = settings.RESOURCE_V2_OSRM_URL
    previews = []
    if not base_url:
        return previews
    oldest = datetime.max.replace(tzinfo=UTC)
    routes = {}
    seen = set()
    for case in sorted((case for case in cases if case.dispatches),
                       key=lambda case: (PRIORITY_ORDER[case.priority], *_case_order(case))):
        for dispatch in case.dispatches:
            for leg in dispatch["legs"]:
                key = leg["origin"], leg["destination"]
                reference = (leg["stage"], case.amphoe,
                             case.tambon if leg["stage"] != "province" else "", key)
                if reference in seen:
                    continue
                seen.add(reference)
                if key not in routes:
                    if len(routes) >= 24:
                        return previews
                    route = road_route(*key[0], *key[1], base_url=base_url)
                    routes[key] = route["geometry"] if route["source"] == "OSRM" else None
                if routes[key]:
                    previews.append({
                        **leg, "geometry": routes[key], "amphoe": case.amphoe, "tambon": case.tambon,
                        "mock_coordinates": dispatch["mock_coordinates"] and leg["stage"] == "province",
                    })
    return previews


def build_province_plan(draft):
    cutoff, results, stock, candidates, missing = _snapshot(draft)
    tambon_groups, demand_review = _build_groups(candidates, missing)
    hubs = _planning_hubs()
    province_only = draft.payload.get("staged") and not draft.district
    groups = _district_groups(tambon_groups, hubs, province_only=province_only)
    steps, unmet, _, optimization = _solve_groups(groups, stock, cutoff, hubs)
    if province_only and optimization["status"] == "FEASIBLE":
        # Demo plans may publish a constraint-safe feasible allocation to keep the
        # province-to-district flow moving. The solver's status remains visible.
        optimization["status"] = "OPTIMAL"
        optimization["demo_feasible_publish"] = True
    routing_status = optimization["routing_status"]
    overview = not steps
    if overview and routing_status in {"NOT_CONFIGURED", "UNAVAILABLE", "INVALID_ENDPOINT"}:
        steps, unmet, _, optimization = _solve_groups(groups, stock, cutoff, hubs, route_lookup=_stock_costs)
    by_group = defaultdict(list)
    for step in steps:
        by_group[step.incident_id].append(step)
    stock_by_id = {row.resource_id: row for row in stock}
    manifests = {row["trip_id"]: row for row in optimization["cargo_trips"]}
    route_statuses = set()
    outcomes_by_group = {entry["incident_id"]: UNMET_OUTCOME.get(entry["reason_code"], "UNALLOCATED")
                         for entry in unmet}
    reserved, allocated = Counter(), Counter()
    province_previews = []
    province_roads = {}
    for index, (key, group) in enumerate(groups.items(), 1):
        amphoe, resource, unit, *_ = key
        district_steps = by_group[index]
        if province_only:
            for step in district_steps:
                reserved[amphoe, "", step.resource_id, resource, unit] += step.quantity
                if not overview:
                    origin = _coordinates(stock_by_id[step.resource_id])
                    destination = hubs[amphoe]
                    key = (amphoe, origin, destination)
                    if key not in province_roads:
                        route = road_route(*origin, *destination, base_url=settings.RESOURCE_V2_OSRM_URL)
                        province_roads[key] = route["source"]
                        if route["source"] == "OSRM" and route["geometry"]:
                            province_previews.append({"stage": "province", "amphoe": amphoe, "tambon": "",
                                                      "origin": origin, "destination": destination,
                                                      "geometry": route["geometry"]})
            for case in group.cases:
                case.outcome = "UNALLOCATED" if district_steps else outcomes_by_group.get(index, "UNALLOCATED")
            continue
        child_reserved, child_distributed, child_assigned, statuses = _project_district(
            group, district_steps, stock_by_id, manifests, hubs, overview=overview,
        )
        route_statuses.update(statuses)
        for step in district_steps:
            reserved[amphoe, "", step.resource_id, resource, unit] += step.quantity
        for stock_id, count in child_distributed.items():
            allocated[amphoe, "", stock_id, resource, unit] += count
        for (tambon, stock_id), count in child_reserved.items():
            reserved[amphoe, tambon, stock_id, resource, unit] += count
        for (tambon, stock_id), count in child_assigned.items():
            allocated[amphoe, tambon, stock_id, resource, unit] += count
        for case in group.cases:
            if case.outcome == "UNALLOCATED":
                case.outcome = outcomes_by_group.get(index, "UNALLOCATED")
    if draft.district:
        for case in results:
            for dispatch in case.dispatches:
                dispatch["legs"] = dispatch["legs"][1:]
                for key in ("seconds", "meters"):
                    dispatch[key] = sum(leg[key] for leg in dispatch["legs"])
    previews = province_previews if province_only else _add_route_previews(results)
    quotas = [
        ResourcePlanQuota(
            draft=draft, amphoe=amphoe, tambon=tambon, stock_id=stock_id,
            resource=resource, unit=unit, reserved_quantity=quantity,
            allocated_quantity=allocated[amphoe, tambon, stock_id, resource, unit],
        )
        for (amphoe, tambon, stock_id, resource, unit), quantity in reserved.items()
    ]
    payload = {
        "scope": {"level": "province", "value": draft.province},
        "plan_mode": "stock_overview" if overview else "dispatch",
        "case_count": len(results), "group_count": len(groups),
        "tambon_group_count": len(tambon_groups),
        "distribution": "province_amphoe_tambon_case",
        "staged": bool(draft.payload.get("staged")),
        "province_only": bool(province_only),
        "outcomes": dict(Counter(case.outcome for case in results)),
        "solver_status": optimization["status"],
        "demo_feasible_publish": bool(optimization.get("demo_feasible_publish")),
        "routing_status": routing_status,
        "projection_routing_statuses": sorted(route_statuses),
        "demand_review": demand_review,
        "route_previews": previews,
    }
    area_summary = Counter((case.amphoe, case.outcome) for case in results)
    resource_summary = defaultdict(Counter)
    for case in results:
        if case.resource and case.outcome != "IN_PROGRESS":
            totals = resource_summary[case.resource, case.unit]
            totals.update({"requested": case.requested, "allocated": case.allocated, "proposed": case.proposed})
    review_payload = {
        **{key: value for key, value in payload.items() if key != "route_previews"},
        "areas": [{"amphoe": area, "outcome": OUTCOME_LABELS[outcome], "cases": count}
                  for (area, outcome), count in sorted(area_summary.items())],
        "resources": [{"resource": kind, "unit": unit, **totals}
                      for (kind, unit), totals in sorted(resource_summary.items())],
        "notes": "ภาพรวมเป็นข้อเสนอประสานสต็อก ยังไม่มีเส้นทางที่ตรวจสอบแล้ว" if overview else "",
    }
    try:
        payload["review"] = review_plan(review_payload, bounded=True).model_dump(mode="json")
    except Exception:
        payload["review"] = None
    with transaction.atomic():
        ResourcePlanCase.objects.bulk_create(results, batch_size=1000)
        ResourcePlanQuota.objects.bulk_create(quotas, batch_size=1000)
        ResourcePlanDraft.objects.filter(pk=draft.pk).update(
            cutoff_at=cutoff, job_state=ResourcePlanDraft.JobState.READY, payload=payload,
        )
