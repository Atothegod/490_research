"""Translate a Django planning snapshot into validated routes, stock and solver demands."""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from math import isfinite

from django.conf import settings

from ...models import Resource
from ...resource_catalog import FIXED_RESOURCE_TYPES, RESOURCE_CATALOG
from ..v1.service import distance_km
from .optimizer import Candidate, Need, PRIORITIES, Vehicle, solve_allocation
from .routing import road_table
from .schemas import CARGO_TYPES, DispatchStep


BOAT_TYPES = {"เรือท้องแบน", "ยานพาหนะทางน้ำ", "ชุดปฏิบัติการทางเรือและกู้ภัย"}
AIR_TYPES = {"ชุดปฏิบัติการเคลื่อนที่เร็ว/อากาศ"}
TRUCK_TYPES = {"รถยกสูง", "รถบรรทุกน้ำ", "ยานพาหนะทางบก"}
EQUIPMENT_TYPES = {"เครื่องสูบน้ำ", "เครื่องกำเนิดไฟฟ้า"}
FREIGHT_TYPES = CARGO_TYPES | EQUIPMENT_TYPES
REASONS = {
    "FIXED_SERVICE": "เป็นบริการประจำที่ ต้องประสานการใช้บริการแยกจากการจัดส่ง",
    "INSUFFICIENT_STOCK": "สต็อกพร้อมส่งที่ตรงชนิดและหน่วยไม่พอ",
    "NO_VALID_ROUTE": "ไม่มีเส้นทางที่ใช้จัดส่งได้",
    "UNSUPPORTED_MODE": "ยังไม่มีข้อมูลเส้นทางที่รองรับเรือหรืออากาศ",
    "NO_CARGO_WEIGHT": "ยังไม่มีน้ำหนักต่อหน่วยที่ยืนยันแล้ว",
    "INSUFFICIENT_TRANSPORT": "รถขนส่งที่ยืนยันความจุและอยู่ต้นทางมีไม่พอ",
    "SOLVER_NOT_OPTIMAL": "solver ยังยืนยันแผนที่เหมาะที่สุดไม่ได้",
    "INVALID_CONFIGURATION": "การตั้งค่าคลังหรือรถขนส่งไม่ถูกต้อง",
}


def _coordinates(row):
    if row.longitude is None or row.latitude is None:
        return None
    lon, lat = float(row.longitude), float(row.latitude)
    if not (isfinite(lon) and isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    return lon, lat


def _grams(kg):
    value = Decimal(str(kg)) * 1000
    if not value.is_finite() or not 0 < value <= 1_000_000_000 or value != value.to_integral_value():
        raise ValueError("cargo weights and capacities must be positive and precise to grams")
    return int(value)


def _transport_config(resources):
    warehouses = settings.RESOURCE_V2_WAREHOUSE_BY_RESOURCE
    if not isinstance(warehouses, dict) or any(not isinstance(v, str) or not v.strip() for v in warehouses.values()):
        raise ValueError("invalid warehouse mapping")
    by_resource = {r.resource_id: warehouses.get(r.resource_id, r.resource_id) for r in resources}
    origins = defaultdict(set)
    for row in resources:
        if point := _coordinates(row):
            origins[by_resource[row.resource_id]].add(point)
    weights = {}
    for row in settings.RESOURCE_V2_CARGO_WEIGHTS:
        key = row["resource_type"], row["unit"]
        if key in weights or key[0] not in FREIGHT_TYPES or not key[1]:
            raise ValueError("invalid or duplicate cargo weight")
        weights[key] = _grams(row["weight_kg"])
    vehicles, ids = [], set()
    for row in settings.RESOURCE_V2_CARGO_VEHICLES:
        vehicle_id, warehouse = row["vehicle_id"], row["warehouse_id"]
        if (not isinstance(vehicle_id, str) or not vehicle_id.strip()
                or vehicle_id.startswith("db:") or vehicle_id in ids or vehicle_id in by_resource):
            raise ValueError("cargo vehicle IDs must be unique and separate from dispatch stock")
        if not isinstance(warehouse, str) or not warehouse.strip() or len(origins[warehouse]) > 1:
            raise ValueError("a cargo warehouse must have a single dispatch origin")
        ids.add(vehicle_id)
        vehicles.append(Vehicle(vehicle_id, warehouse, _grams(row["capacity_kg"])))
    for row in resources:
        warehouse = by_resource[row.resource_id]
        if (row.transport_mode == Resource.TransportMode.ROAD
                and row.resource_name not in BOAT_TYPES | AIR_TYPES | {"รถบรรทุกน้ำ"}
                and row.payload_kg_per_unit is not None
                and _coordinates(row) is not None and len(origins[warehouse]) == 1):
            vehicles.append(Vehicle(f"db:{row.resource_id}", warehouse,
                                    _grams(row.payload_kg_per_unit), stock_id=row.resource_id))
    return by_resource, weights, vehicles


def _route_issue(resource_type, transport_mode, constraints, origin, destination):
    if (transport_mode in {Resource.TransportMode.WATER, Resource.TransportMode.AIR}
            or resource_type in BOAT_TYPES | AIR_TYPES):
        return "UNSUPPORTED_MODE"
    if (constraints.intersection({"CONSTRAINT_NO_ROAD", "CONSTRAINT_ROAD_CLOSED"})
            or ("CONSTRAINT_NO_TRUCK" in constraints and resource_type in FREIGHT_TYPES | TRUCK_TYPES)):
        return "ACCESS_RESTRICTED"
    if origin is None or destination is None:
        return "MISSING_COORDINATES"
    return None


def _warehouse_reason(option, stock_by_warehouse, routable, selected_warehouses, max_payload):
    """Explain observable trade-offs without guessing why a global optimum used a row."""
    need = option.need
    eligible = [route for route in routable
                if not need.cargo or (route.grams_per_unit is not None
                                      and max_payload[route.warehouse_id] >= route.grams_per_unit)]
    if len(selected_warehouses) > 1:
        if max(stock_by_warehouse.values()) < need.quantity:
            return "แบ่งส่งจากหลายคลัง เพราะแต่ละคลังมีของไม่พอส่งครบ"
        return "แบ่งส่งจากหลายคลังตามแผนจัดสรรรวม"
    if len(stock_by_warehouse) == 1:
        return "มีสต็อกพร้อมส่งตรงชนิดและหน่วยที่คลังนี้แห่งเดียว"
    if len({route.warehouse_id for route in routable}) == 1:
        return "มีของหลายคลัง แต่มีเส้นทางใช้ได้จากคลังนี้แห่งเดียว"
    if need.cargo and len({route.warehouse_id for route in eligible}) == 1:
        return "เป็นคลังเดียวที่มีเส้นทางและรถที่บรรทุกของได้"
    alternatives = [route for route in eligible if route.warehouse_id != option.warehouse_id]
    minutes = f"{option.seconds / 60:.2f}".rstrip("0").rstrip(".")
    if alternatives and all(option.seconds < route.seconds for route in alternatives):
        return f"ใช้เวลาเดินทางน้อยที่สุดในตัวเลือกที่ส่งได้ ({minutes} นาที)"
    if alternatives and all((option.seconds, option.meters) < (route.seconds, route.meters)
                            for route in alternatives):
        return "ใช้เวลาเดินทางน้อยที่สุด และระยะทางสั้นกว่าเมื่อเวลาเท่ากัน"
    return f"มีของและเส้นทางใช้ได้ ({minutes} นาที) ตามแผนจัดสรรรวมทุกเคส"


def build_optimized_dispatch(assessments, incidents, resources, planned_at, scores, components,
                             *, require_equipment_transport=False, route_lookup=None, keep_feasible=False):
    config_error = None
    try:
        warehouses, weights, vehicles = _transport_config(resources)
    except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
        config_error = str(exc)
        warehouses, weights, vehicles = {}, {}, []

    resource_by_id = {r.resource_id: r for r in resources}
    inventory, weight_by_resource = defaultdict(list), {}
    for resource in resources:
        # Older inventory rows can omit a unit. Only use a declared catalog unit to resolve it.
        unit = resource.unit.strip() or RESOURCE_CATALOG.get(resource.resource_name, "")
        if unit:
            key = resource.resource_name, unit
            inventory[key].append(resource)
            weight_by_resource[resource.resource_id] = (
                _grams(resource.weight_kg_per_unit)
                if resource.weight_kg_per_unit is not None else weights.get(key)
            )

    needs, demands, constraints_by_id, missing_reported_at = [], {}, {}, []
    for assessment in assessments:
        case_id = assessment.incident_id
        incident = incidents[case_id]
        reported = incident.reported_at
        if reported is None or reported > planned_at:
            missing_reported_at.append(case_id)
        waiting = max(0, int((planned_at - reported).total_seconds())) if reported else 0
        rank = int(components[case_id]["reported_or_escalated_priority"]) // 100
        constraints_by_id[case_id] = set(incident.access_constraints or []) | set(assessment.constraints)
        for index, demand in enumerate(assessment.demands, 1):
            resource_type = demand.resource_type
            unit = demand.unit.strip()
            if unit in {"", "หน่วย"}:
                unit = RESOURCE_CATALOG.get(resource_type, unit or "หน่วย")
            key = resource_type, unit
            cargo = resource_type in CARGO_TYPES or (
                resource_type in EQUIPMENT_TYPES
                and (require_equipment_transport
                     or any(weight_by_resource[r.resource_id] is not None for r in inventory[key]))
            )
            need = Need(f"I{case_id}-{index}", case_id, demand.quantity, PRIORITIES[4 - rank],
                        waiting, cargo)
            needs.append(need)
            demands[need.id] = (key, demand)

    required = Counter()
    for need in needs:
        required[demands[need.id][0]] += need.quantity
    stock_check = []
    for (kind, unit), total in sorted(required.items()):
        fixed = kind in FIXED_RESOURCE_TYPES
        quantity = sum(r.quantity for r in inventory[kind, unit])
        stock_check.append({"resource_name": kind, "unit": unit, "required_qty": total,
                            "available_qty": quantity, "stock_gap_qty": None if fixed else max(0, total - quantity),
                            "scope": "fixed_service" if fixed else "dispatchable_stock"})

    options, road_pairs, route_issues = defaultdict(list), set(), defaultdict(list)
    for need in needs:
        (kind, unit), _ = demands[need.id]
        incident = incidents[need.incident_id]
        destination = _coordinates(incident)
        for row in inventory[kind, unit]:
            origin = _coordinates(row)
            issue = _route_issue(kind, row.transport_mode, constraints_by_id[need.incident_id],
                                 origin, destination)
            options[need.id].append((row, origin, destination, issue))
            if not issue and not config_error:
                road_pairs.add((origin, destination))
    lookup = route_lookup or road_table
    costs, routing_status = lookup(road_pairs, settings.RESOURCE_V2_OSRM_URL)
    candidates = []
    for need in needs:
        for row, origin, destination, issue in options[need.id]:
            cost = costs.get((origin, destination)) if not issue else None
            if cost is not None:
                candidates.append(Candidate(need, row.resource_id, warehouses[row.resource_id],
                                            cost.seconds, cost.meters, weight_by_resource[row.resource_id]))
            else:
                route_issues[need.id].append({
                    "resource_id": row.resource_id,
                    "reason_code": issue or ("OSRM_" + routing_status if routing_status != "OK" else "NO_OSRM_ROUTE"),
                    "straight_line_km": round(distance_km(origin[1], origin[0], destination[1], destination[0]), 2)
                    if origin is not None and destination is not None else None,
                })

    stock = {r.resource_id: r.quantity for r in resources}
    solution = None if config_error else solve_allocation(needs, candidates, stock, vehicles, keep_feasible=keep_feasible)
    status = solution.status if solution else "INVALID_CONFIGURATION"
    allocations = solution.allocations if solution else []
    by_need, selected_warehouses = defaultdict(list), defaultdict(set)
    for candidate in candidates:
        by_need[candidate.need.id].append(candidate)
    for option, _, _ in allocations:
        selected_warehouses[option.need.id].add(option.warehouse_id)
    max_payload = defaultdict(int)
    for vehicle in vehicles:
        max_payload[vehicle.warehouse_id] = max(max_payload[vehicle.warehouse_id], vehicle.capacity_grams)
    stock_by_need = defaultdict(Counter)
    for need_id, rows in options.items():
        for row, *_ in rows:
            stock_by_need[need_id][warehouses.get(row.resource_id, row.resource_id)] += row.quantity

    routed, unmet, notes = [], [], defaultdict(list)
    fulfilled, used_stock, trips = Counter(), Counter(), {}
    for option, quantity, vehicle in allocations:
        need = option.need
        (kind, unit), _ = demands[need.id]
        incident, row = incidents[need.incident_id], resource_by_id[option.stock_id]
        trip_id = vehicle.id if vehicle else None
        fulfilled[need.id] += quantity
        used_stock[row.resource_id] += quantity
        if vehicle:
            manifest = trips.setdefault(trip_id, {
                "trip_id": trip_id, "vehicle_id": vehicle.id, "warehouse_id": option.warehouse_id,
                "vehicle_resource_id": vehicle.stock_id,
                "incident_id": incident.id, "capacity_kg": vehicle.capacity_grams / 1000,
                "load_kg": 0, "duration_minutes": round(option.seconds / 60, 2),
                "distance_km": option.meters / 1000, "loads": [],
            })
            load_kg = quantity * option.grams_per_unit / 1000
            manifest["loads"].append({"need_id": need.id, "resource_id": row.resource_id,
                                      "quantity": quantity, "unit": unit, "load_kg": load_kg})
        rationale = _warehouse_reason(option, stock_by_need[need.id], by_need[need.id],
                                      selected_warehouses[need.id], max_payload)
        if kind in EQUIPMENT_TYPES and not vehicle:
            rationale += " · ยังยืนยันเที่ยวขนส่งไม่ได้ เพราะไม่มีน้ำหนักต่อหน่วย"
        location = f" (ต.{row.tambon})" if row.tambon else ""
        note = f"{kind} จากคลัง {option.warehouse_id}{location} — {rationale}"
        if note not in notes[incident.id]:
            notes[incident.id].append(note)
        routed.append(DispatchStep(
            order=0, incident_id=incident.id, priority=need.priority, problem=incident.problem,
            tambon=incident.tambon, amphoe=incident.amphoe, resource_id=row.resource_id,
            resource_name=kind, quantity=quantity, center_lat=float(row.latitude),
            center_lon=float(row.longitude), incident_lat=float(incident.latitude),
            incident_lon=float(incident.longitude), distance_km=option.meters / 1000,
            duration_minutes=round(option.seconds / 60, 2), route_source="OSRM",
            score=scores[incident.id], reason=rationale + (" · พิกัดคลังจำลอง" if row.mock_coordinates else ""),
            need_id=need.id, unit=unit,
            warehouse_id=option.warehouse_id, waiting_seconds=need.waiting_seconds, trip_id=trip_id,
        ))

    for trip in trips.values():
        if trip["vehicle_resource_id"] is not None:
            used_stock[trip["vehicle_resource_id"]] += 1
        trip["load_kg"] = round(sum(row["load_kg"] for row in trip["loads"]), 3)

    for need in needs:
        (kind, unit), _ = demands[need.id]
        shortage = need.quantity - fulfilled[need.id]
        if not shortage:
            continue
        if kind in FIXED_RESOURCE_TYPES:
            code = "FIXED_SERVICE"
        elif not options[need.id]:
            code = "INSUFFICIENT_STOCK"
        elif config_error:
            code = "INVALID_CONFIGURATION"
        elif not by_need[need.id]:
            code = ("UNSUPPORTED_MODE" if all(row["reason_code"] == "UNSUPPORTED_MODE"
                                               for row in route_issues[need.id]) else "NO_VALID_ROUTE")
        elif need.cargo and all(c.grams_per_unit is None for c in by_need[need.id]):
            code = "NO_CARGO_WEIGHT"
        elif status != "OPTIMAL":
            code = "SOLVER_NOT_OPTIMAL"
        else:
            routable_left = [c for c in by_need[need.id] if stock[c.stock_id] > used_stock[c.stock_id]]
            unroutable_left = sum(stock[r["resource_id"]] - used_stock[r["resource_id"]]
                                  for r in route_issues[need.id])
            if need.cargo and routable_left:
                code = ("NO_CARGO_WEIGHT" if all(c.grams_per_unit is None for c in routable_left)
                        else "INSUFFICIENT_TRANSPORT")
            elif unroutable_left:
                code = "NO_VALID_ROUTE"
            else:
                code = "INSUFFICIENT_STOCK"
        unmet.append({
            "incident_id": need.incident_id, "need_id": need.id, "resource_name": kind, "unit": unit,
            "requested": need.quantity, "shortage": shortage, "waiting_seconds": need.waiting_seconds,
            "reason_code": code, "reason": REASONS[code], "route_options": route_issues[need.id],
        })

    optimization = {
        "status": status, "failed_stage": solution.failed_stage if solution else "configuration",
        "objectives": solution.objectives if solution else {}, "planned_at": planned_at.isoformat(),
        "stock_check": stock_check, "cargo_trips": list(trips.values()),
        "routing_status": routing_status, "missing_or_future_reported_at": missing_reported_at,
        "invalid_transport_config": bool(config_error),
    }
    return routed, unmet, notes, optimization
