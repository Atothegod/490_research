from collections import defaultdict

from django.conf import settings
from django.utils import timezone

from ...models import Resource
from ...resource_catalog import FIXED_RESOURCE_TYPES, RESOURCE_CATALOG
from ..v1.service import distance_km, recorded_demand
from .demand_agent import extract_assessments, review_plan
from .routing import road_route
from .schemas import (
    AreaPlan, DecisionTrace, DispatchStep, IncidentAssessment, PlanReview, ResourceDemand,
    ShelterRecommendation,
)


PRIORITY_WEIGHT = {"CRITICAL": 400, "HIGH": 300, "MEDIUM": 200, "LOW": 100}
SHELTER_TYPE = "ศูนย์พักพิงชั่วคราว"
AREA_FIELDS = {"province": "province", "amphoe": "amphoe", "district": "amphoe",
               "tambon": "tambon", "subdistrict": "tambon"}
UNSCOPED_VALUES = {"", "เหตุที่ผ่านตัวกรอง", "เหตุที่ผ่านตัวกรองทั้งหมด"}
MISSION_BY_RESOURCE = {
    "เรือท้องแบน": "RESCUE", "รถยกสูง": "RESCUE",
    "ถุงยังชีพ": "RELIEF", "รถบรรทุกน้ำ": "RELIEF",
    "ทีมแพทย์ฉุกเฉิน (EMS)": "MEDICAL", "เครื่องสูบน้ำ": "CLEARANCE",
    "การแพทย์": "MEDICAL", "ยานพาหนะทางน้ำ": "RESCUE", "ยานพาหนะทางบก": "RESCUE",
    "อาหารและสิ่งของยังชีพ": "RELIEF", "เครื่องกำเนิดไฟฟ้า": "POWER_COMMS", "กำลังคน": "OTHER",
}


def _fallback_assessment(incident):
    resource, quantity = recorded_demand(incident)
    demands = [] if incident.qty_needed == 0 else [ResourceDemand(
        resource_type=resource, quantity=min(quantity, 100),
        unit=RESOURCE_CATALOG.get(resource, "หน่วย"), basis="ข้อมูลเหตุหรือกฎ v1",
        confidence=0.35,
    )]
    return IncidentAssessment(
        incident_id=incident.id, mission_type=MISSION_BY_RESOURCE.get(resource, "OTHER"),
        situation_summary=incident.problem, inferred_priority=incident.priority,
        demands=demands,
        constraints=incident.access_constraints,
        missing_information=["ควรให้เจ้าหน้าที่ตรวจสอบประเภทและจำนวนทรัพยากร"],
        evidence=[incident.problem], confidence=0.35,
    )


def _assess(incidents):
    assessments, llm_used = [], True
    try:
        for start in range(0, len(incidents), 25):
            assessments.extend(extract_assessments(incidents[start:start + 25]))
    except Exception:
        assessments, llm_used = [], False
    by_id = {item.incident_id: item for item in assessments}
    valid = []
    for incident in incidents:
        item = by_id.get(incident.id)
        if incident.qty_needed == 0:
            item = _fallback_assessment(incident)
        elif not item or not item.demands:
            item = _fallback_assessment(incident)
            llm_used = False
        valid.append(item)
    return valid, llm_used


def _priority(incident, assessment):
    reported = PRIORITY_WEIGHT.get(incident.priority, 100)
    inferred = PRIORITY_WEIGHT.get(assessment.inferred_priority, 100)
    effective = max(reported, inferred)  # AI may escalate but never downgrade reported urgency.
    vulnerable = min(len(incident.vulnerable_people or []), 10) * 12
    life_words = ("เสียชีวิต", "หมดสติ", "หายใจ", "ติดค้าง", "เด็ก", "ผู้สูงอายุ", "พิการ")
    life_safety = 35 if any(word in (incident.problem or "") for word in life_words) else 0
    return effective + vulnerable + life_safety, {
        "reported_or_escalated_priority": float(effective),
        "vulnerable_people": float(vulnerable), "life_safety_signal": float(life_safety),
    }


def _greedy_dispatch(ordered, incident_by_id, resources, score_by_id):
    remaining = {r.id: r.quantity for r in resources}
    raw_steps, unmet, allocation_notes = [], [], defaultdict(list)

    for assessment in ordered:
        incident = incident_by_id[assessment.incident_id]
        for demand in assessment.demands:
            needed = demand.quantity
            candidates = [r for r in resources if r.resource_name == demand.resource_type and remaining[r.id] > 0]
            # Geographic distance is a deterministic tie-breaker; road distance is resolved after allocation.
            candidates.sort(key=lambda r: (
                distance_km(r.latitude, r.longitude, incident.latitude, incident.longitude),
                -remaining[r.id], r.resource_id,
            ))
            for resource in candidates:
                if needed <= 0:
                    break
                quantity = min(needed, remaining[resource.id])
                remaining[resource.id] -= quantity
                needed -= quantity
                raw_steps.append((assessment, incident, demand, resource, quantity))
                allocation_notes[incident.id].append(
                    f"เลือก {resource.resource_id} เพราะมี {demand.resource_type} คงเหลือและใกล้กว่าผู้สมัครลำดับถัดไป"
                )
            if needed:
                unmet.append({
                    "incident_id": incident.id, "resource_name": demand.resource_type,
                    "requested": demand.quantity, "shortage": needed,
                    "reason": "สต็อกที่เข้าเงื่อนไขไม่เพียงพอ",
                })

    routed = []
    route_cache, osrm_count = {}, 0
    for assessment, incident, demand, resource, quantity in raw_steps:
        key = (float(resource.longitude), float(resource.latitude), float(incident.longitude), float(incident.latitude))
        if key not in route_cache:
            route_cache[key] = road_route(*key) if osrm_count < 25 else {
                "distance_km": distance_km(resource.latitude, resource.longitude, incident.latitude, incident.longitude),
                "duration_minutes": None,
                "geometry": [[float(resource.longitude), float(resource.latitude)], [float(incident.longitude), float(incident.latitude)]],
                "source": "STRAIGHT_LINE",
            }
            osrm_count += 1
        route = route_cache[key]
        routed.append(DispatchStep(
            order=0, incident_id=incident.id, priority=incident.priority, problem=incident.problem,
            tambon=incident.tambon, amphoe=incident.amphoe,
            resource_id=resource.resource_id, resource_name=resource.resource_name, quantity=quantity,
            center_lat=float(resource.latitude), center_lon=float(resource.longitude),
            incident_lat=float(incident.latitude), incident_lon=float(incident.longitude),
            distance_km=round(route["distance_km"], 2), duration_minutes=route["duration_minutes"],
            route_geometry=route["geometry"], route_source=route["source"],
            score=round(score_by_id[incident.id] - route["distance_km"], 2),
            reason=f"{demand.basis}; เลือกคลังที่มีสต็อกและระยะทางต่ำสุดภายใต้ลำดับความเร่งด่วน",
        ))

    return routed, unmet, allocation_notes


def _select_incidents(incidents, scope):
    scope = scope or {}
    field = AREA_FIELDS.get(scope.get("level"))
    value = (scope.get("value") or "").strip()
    if field is None or value in UNSCOPED_VALUES:
        return list(incidents)
    if value == "ไม่ระบุ":
        value = ""
    return [incident for incident in incidents if getattr(incident, field) == value]


def _recommend_shelters(assessments, incident_by_id):
    cases = []
    for assessment in assessments:
        case = incident_by_id[assessment.incident_id]
        if (any(d.resource_type == SHELTER_TYPE for d in assessment.demands)
                or (case.inferred_resource == SHELTER_TYPE and case.qty_needed)):
            cases.append(case)
    if not cases:
        return []
    shelters = list(Resource.objects.filter(
        status="Available", quantity__gt=0, resource_name=SHELTER_TYPE,
        latitude__range=(-90, 90), longitude__range=(-180, 180),
    ))
    if not shelters:
        return []
    recommendations = []
    for case in cases:
        if not (-90 <= case.latitude <= 90 and -180 <= case.longitude <= 180):
            continue
        distance, _, closest = min(
            (distance_km(case.latitude, case.longitude, shelter.latitude, shelter.longitude),
             shelter.resource_id, shelter) for shelter in shelters
        )
        recommendations.append(ShelterRecommendation(
            incident_id=case.id, resource_id=closest.resource_id, tambon=closest.tambon,
            amphoe=closest.amphoe, province=closest.province, straight_line_km=round(distance, 2),
        ))
    return recommendations


def build_area_plan(incidents, scope=None):
    planned_at = timezone.now()
    use_optimizer = settings.RESOURCE_V2_OPTIMIZER_ENABLED
    incidents = _select_incidents(incidents, scope)
    incident_by_id = {row.id: row for row in incidents}
    assessments, llm_used = _assess(incidents)
    stock = (Resource.objects.filter(status="Available", quantity__gt=0)
             .exclude(resource_name__in=FIXED_RESOURCE_TYPES) if use_optimizer else Resource.dispatchable())
    resources = list(stock.order_by("resource_id"))
    score_by_id, components_by_id = {}, {}
    for assessment in assessments:
        incident = incident_by_id[assessment.incident_id]
        score_by_id[incident.id], components_by_id[incident.id] = _priority(incident, assessment)

    def incident_order(assessment):
        case_id = assessment.incident_id
        incident = incident_by_id[case_id]
        if use_optimizer:
            return (-components_by_id[case_id]["reported_or_escalated_priority"],
                    min(incident.reported_at or planned_at, planned_at), case_id)
        return -score_by_id[case_id], incident.updated_at, case_id

    ordered = sorted(assessments, key=incident_order)
    optimization = None
    if use_optimizer:
        from .optimization_service import build_optimized_dispatch

        routed, unmet, allocation_notes, optimization = build_optimized_dispatch(
            ordered, incident_by_id, resources, planned_at, score_by_id, components_by_id,
        )
        rank = {assessment.incident_id: index for index, assessment in enumerate(ordered)}
        routed.sort(key=lambda s: (rank[s.incident_id], s.duration_minutes, s.distance_km, s.resource_id))
    else:
        routed, unmet, allocation_notes = _greedy_dispatch(ordered, incident_by_id, resources, score_by_id)
        routed.sort(key=lambda s: (-score_by_id[s.incident_id], s.distance_km, s.incident_id, s.resource_id))
    for order, step in enumerate(routed, 1):
        step.order = order

    shelter_recommendations = _recommend_shelters(ordered, incident_by_id)
    suggested_incidents = {row.incident_id for row in shelter_recommendations}
    unmet = [row for row in unmet if not (
        row["resource_name"] == SHELTER_TYPE and row["incident_id"] in suggested_incidents
    )]
    for row in unmet:
        if row["resource_name"] == SHELTER_TYPE:
            row["reason_code"] = "FIXED_SERVICE"
            row["reason"] = "ยังแนะนำศูนย์พักพิงไม่ได้ กรุณาตรวจสอบศูนย์ที่เปิดและพิกัดของเคส"
    for row in shelter_recommendations:
        allocation_notes[row.incident_id].append(
            f"แนะนำศูนย์พักพิง {row.resource_id} · ระยะเส้นตรง {row.straight_line_km:g} กม. · รอตรวจสอบที่ว่าง"
        )

    traces = []
    for index, assessment in enumerate(ordered, 1):
        incident = incident_by_id[assessment.incident_id]
        checks = ["ไม่ลดระดับต่ำกว่าความเร่งด่วนที่ผู้แจ้งรายงาน", "Resource ID มีอยู่ในฐานข้อมูล", "ยอดจัดสรรรวมไม่เกินสต็อก"]
        if optimization:
            checks.append("ตรวจชนิด หน่วย สถานะสต็อก เส้นทาง และความจุรถขนส่ง")
        if assessment.confidence < 0.6:
            checks.append("ความมั่นใจต่ำ: ต้องให้เจ้าหน้าที่ตรวจ demand")
        traces.append(DecisionTrace(
            incident_id=incident.id, priority_score=score_by_id[incident.id],
            score_components=components_by_id[incident.id], extracted_demands=assessment.demands,
            constraints=assessment.constraints, evidence=assessment.evidence,
            missing_information=assessment.missing_information,
            allocation_reason="; ".join(allocation_notes[incident.id]) or "ไม่มีรายการจัดสรรในร่าง",
            sequence_reason=(
                f"ลำดับแสดงผลที่ {index}: ระดับความเร่งด่วนและเวลาแจ้งเหตุ; solver จัดสรรทุกเคสพร้อมกัน"
                if use_optimizer else
                f"ลำดับเหตุที่ {index}: คะแนน {score_by_id[incident.id]:.0f}; เรียงตาม priority, กลุ่มเปราะบาง, สัญญาณอันตราย แล้วจึงระยะทาง"
            ),
            validation_checks=checks,
        ))

    used = defaultdict(int)
    for step in routed:
        used[step.resource_id] += step.quantity
    transport_reserved = defaultdict(int)
    if optimization:
        for trip in optimization["cargo_trips"]:
            if trip["vehicle_resource_id"]:
                transport_reserved[trip["vehicle_resource_id"]] += 1
    stock_summary = []
    stock_groups = defaultdict(list)
    for row in resources:
        unit = (row.unit.strip() or RESOURCE_CATALOG.get(row.resource_name, "")) if use_optimizer else None
        stock_groups[row.resource_name, unit].append(row)
    for (name, unit), rows in sorted(stock_groups.items()):
        before = sum(row.quantity for row in rows)
        allocated = sum(used[row.resource_id] for row in rows)
        reserved = sum(transport_reserved[row.resource_id] for row in rows)
        summary = {"resource_name": name, "available_before": before,
                   "allocated": allocated, "remaining": before - allocated - reserved}
        if use_optimizer:
            summary["unit"] = unit
            summary["transport_reserved"] = reserved
        stock_summary.append(summary)

    review_payload = {
        "scope": scope, "incident_count": len(incidents),
        "unmet": [{k: v for k, v in item.items() if k != "route_options"} for item in unmet],
        "dispatch": [s.model_dump(exclude={"route_geometry", "problem"}) for s in routed[:40]],
        "traces": [t.model_dump() for t in traces[:25]],
        "shelter_recommendations": [row.model_dump() for row in shelter_recommendations],
    }
    try:
        ai_review = review_plan(review_payload)
    except Exception:
        ai_review = PlanReview(
            executive_summary=f"ร่างแผนครอบคลุม {len({s.incident_id for s in routed})} จาก {len(incidents)} เหตุ",
            critical_risks=["AI review ไม่พร้อมใช้งาน ต้องตรวจร่างด้วยเจ้าหน้าที่"],
            assumptions=["ข้อมูลสต็อกและพิกัดในฐานข้อมูลเป็นปัจจุบัน"],
            recommended_actions=["ยืนยันสภาพถนนและจำนวนผู้ประสบภัยก่อนส่งกำลัง"],
        )
        llm_used = False
    routing_mode = "OSRM" if routed and all(s.route_source == "OSRM" for s in routed) else "MIXED_OR_STRAIGHT_LINE"
    warnings = [
        "เป็นร่างแผน ไม่มีการหักสต็อกหรือสั่งส่งกำลังจนกว่าเจ้าหน้าที่อนุมัติ",
        "Decision Trace เป็น audit rationale จากข้อมูลที่ให้ ไม่ใช่ hidden chain-of-thought ของโมเดล",
        "เส้นทาง OSRM ไม่ทราบถนนน้ำท่วมหรือถนนปิดหากยังไม่มี live road-closure feed",
    ]
    if optimization:
        routing_mode = "OSRM_TABLE"
        warnings.append("OSRM Table ให้ระยะและเวลา เส้นที่แสดงบนแผนที่เชื่อมจุดต้นทางกับปลายทาง")
        if any(row.mock_coordinates for row in resources):
            warnings.append("มีพิกัดคลังจำลองในสต็อกที่นำมาวางแผน")
        if optimization["status"] != "OPTIMAL":
            warnings.append(f"CP-SAT: {optimization['status']} ({optimization['failed_stage']})")
    return AreaPlan(
        algorithm=("LLM demand extraction + CP-SAT + OSRM Table" if use_optimizer
                   else "LLM demand extraction + greedy allocation + road routing"),
        scope=scope or {"level": "selection", "value": "selected incidents"},
        incident_count=len(incidents), planned_incident_count=len({s.incident_id for s in routed}),
        total_allocated=sum(s.quantity for s in routed), dispatch_steps=routed,
        assessments=assessments, decision_traces=traces, unmet=unmet,
        stock_summary=stock_summary, ai_review=ai_review, llm_used=llm_used, routing_mode=routing_mode,
        warnings=warnings, optimization=optimization, shelter_recommendations=shelter_recommendations,
    )
