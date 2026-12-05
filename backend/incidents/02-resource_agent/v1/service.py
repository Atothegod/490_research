"""Resource Agent v1: auditable, deterministic multi-incident dispatch planning.

The language model is deliberately not allowed to choose stock or quantities.  V1
uses priority-constrained greedy allocation and geographic travel cost.  This is a
safe baseline for later comparison with MILP/VRP (v2) or learned policies.
"""

import math
import re
from collections import defaultdict

from pydantic import BaseModel, Field

from ...models import Incident, Resource
from ...resource_catalog import RESOURCE_CATALOG


PRIORITY_WEIGHT = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1}
RESOURCE_RULES = {
    "medical": ("การแพทย์", ("บาดเจ็บ", "ผู้ป่วย", "หมดสติ", "ยา", "แพทย์", "พยาบาล")),
    "rescue": ("ยานพาหนะทางน้ำ", ("ติดค้าง", "อพยพ", "น้ำไหลเชี่ยว", "น้ำท่วมสูง", "เรือ")),
    "clearance": ("กำลังคน", ("ถนน", "สะพาน", "ต้นไม้", "เศษซาก", "ดินถล่ม")),
    "power": ("เครื่องกำเนิดไฟฟ้า", ("ไฟดับ", "ไฟฟ้า", "สื่อสาร")),
    "relief": ("อาหารและสิ่งของยังชีพ", ("อาหาร", "น้ำดื่ม", "น้ำสะอาด", "ศูนย์พักพิง", "ยังชีพ")),
}


class DispatchStep(BaseModel):
    order: int
    incident_id: int
    priority: str
    problem: str
    tambon: str
    amphoe: str
    resource_id: str
    resource_name: str
    quantity: int = Field(gt=0)
    center_lat: float
    center_lon: float
    incident_lat: float
    incident_lon: float
    distance_km: float
    score: float
    reason: str


class AreaPlan(BaseModel):
    agent_version: str = "resource_agent_v1"
    algorithm: str = "priority-constrained greedy allocation + geographic travel cost"
    scope: dict
    incident_count: int
    planned_incident_count: int
    total_allocated: int
    dispatch_steps: list[DispatchStep]
    unmet: list[dict]
    stock_summary: list[dict]
    warnings: list[str]


def distance_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def infer_resource(problem):
    text = problem or ""
    for _, (resource_name, keywords) in RESOURCE_RULES.items():
        if any(word in text for word in keywords):
            return resource_name
    return "กำลังคน"


def estimate_demand(incident):
    """Prefer people/item counts and avoid treating flood depth (cm) as demand."""
    matches = re.findall(r"(\d+)\s*(?:คน|ราย|ครัวเรือน|ชุด|เครื่อง|คัน)", incident.problem or "")
    if matches:
        return max(1, min(int(matches[0]), 100))
    return {"CRITICAL": 10, "HIGH": 6, "MEDIUM": 3, "LOW": 1}.get(incident.priority, 1)


def recorded_demand(incident):
    if incident.inferred_resource in RESOURCE_CATALOG:
        return incident.inferred_resource, incident.qty_needed or 1
    return infer_resource(incident.problem), estimate_demand(incident)


def urgency_score(incident):
    vulnerable = len(incident.vulnerable_people or [])
    return PRIORITY_WEIGHT.get(incident.priority, 1) * 100 + min(vulnerable, 10) * 5


def build_area_plan(incidents, scope=None):
    incidents = list(incidents)
    resources = list(Resource.dispatchable().order_by("resource_id"))
    remaining = {r.id: r.quantity for r in resources}
    initial = dict(remaining)
    steps, unmet = [], []

    # Life-safety priority is a hard ordering constraint; distance breaks ties.
    ordered = sorted(incidents, key=lambda i: (-urgency_score(i), i.updated_at, i.id))
    for incident in ordered:
        if incident.qty_needed == 0:
            continue
        resource_name, needed = recorded_demand(incident)
        candidates = [r for r in resources if r.resource_name == resource_name and remaining[r.id] > 0]
        candidates.sort(key=lambda r: (
            distance_km(r.latitude, r.longitude, incident.latitude, incident.longitude),
            -remaining[r.id], r.resource_id,
        ))
        for resource in candidates:
            if needed <= 0:
                break
            distance = distance_km(resource.latitude, resource.longitude, incident.latitude, incident.longitude)
            quantity = min(needed, remaining[resource.id])
            remaining[resource.id] -= quantity
            needed -= quantity
            score = urgency_score(incident) - distance
            steps.append(DispatchStep(
                order=0, incident_id=incident.id, priority=incident.priority,
                problem=incident.problem, tambon=incident.tambon, amphoe=incident.amphoe,
                resource_id=resource.resource_id, resource_name=resource.resource_name,
                quantity=quantity, center_lat=float(resource.latitude), center_lon=float(resource.longitude),
                incident_lat=float(incident.latitude), incident_lon=float(incident.longitude),
                distance_km=round(distance, 2), score=round(score, 2),
                reason=f"{incident.priority}: ส่งจากศูนย์ที่ใกล้ที่สุดซึ่งยังมีสต็อก",
            ))
        if needed:
            unmet.append({"incident_id": incident.id, "resource_name": resource_name, "shortage": needed})

    # Dispatch sequence: hard priority first, then shortest available trip.
    steps.sort(key=lambda s: (-PRIORITY_WEIGHT.get(s.priority, 1), s.distance_km, -s.score, s.incident_id))
    for order, step in enumerate(steps, 1):
        step.order = order

    used = defaultdict(int)
    for step in steps:
        used[step.resource_name] += step.quantity
    stock_summary = []
    for name in sorted({r.resource_name for r in resources}):
        ids = [r.id for r in resources if r.resource_name == name]
        stock_summary.append({
            "resource_name": name,
            "available_before": sum(initial[i] for i in ids),
            "allocated": used[name],
            "remaining": sum(remaining[i] for i in ids),
        })
    return AreaPlan(
        scope=scope or {"level": "selection", "value": "selected incidents"},
        incident_count=len(incidents),
        planned_incident_count=len({s.incident_id for s in steps}),
        total_allocated=sum(s.quantity for s in steps),
        dispatch_steps=steps, unmet=unmet, stock_summary=stock_summary,
        warnings=[
            "เป็นแผนจำลองและยังไม่หักสต็อกจริง ต้องให้เจ้าหน้าที่ยืนยันก่อนส่งกำลัง",
            "v1 ใช้ระยะทางเส้นตรง ไม่รวมสภาพถนน น้ำท่วม เวลาปฏิบัติงาน และความจุรถ",
            "เมื่อมีข้อมูลเส้นทางและยานพาหนะ ควรยกระดับเป็น VRP/MILP ใน resource_agent_v2",
        ],
    )
