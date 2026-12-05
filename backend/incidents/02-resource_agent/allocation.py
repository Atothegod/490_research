import json
import math
import os
import re
from typing import Literal

import dspy
from pydantic import BaseModel, Field

from ..models import Incident, Resource
from ..resource_catalog import RESOURCE_CATALOG


CATEGORY_RESOURCES = {
    "Rescue_Evacuation": {"ยานพาหนะทางน้ำ", "ยานพาหนะทางบก", "กำลังคน"},
    "Medical_EMS": {"การแพทย์", "กำลังคน", "ยานพาหนะทางบก"},
    "Relief_Supplies": {"อาหารและสิ่งของยังชีพ", "ยานพาหนะทางบก", "กำลังคน"},
    "Clearance_Repair": {"กำลังคน", "ยานพาหนะทางบก", "เครื่องกำเนิดไฟฟ้า"},
    "Other": set(),
}


class AllocationItem(BaseModel):
    resource_id: str
    resource_name: str
    allocated_quantity: int = Field(gt=0)
    available_quantity: int = Field(ge=0)
    matched_need: str
    tambon: str
    amphoe: str
    score: float
    reason: str


class AllocationProposal(BaseModel):
    incident_id: int
    priority: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    allocations: list[AllocationItem]
    unmet_needs: list[str]
    warnings: list[str]
    explanation: str


class AllocationExplanation(dspy.Signature):
    """สรุปข้อเสนอจัดสรรทรัพยากรภาษาไทยอย่างกระชับจากข้อมูลที่ให้เท่านั้น
    ห้ามสร้าง resource_id จำนวน สถานที่ หรือข้อเท็จจริงใหม่ และต้องย้ำว่าเป็นข้อเสนอรอเจ้าหน้าที่ยืนยัน
    """
    incident: str = dspy.InputField()
    computed_proposal: str = dspy.InputField()
    explanation: str = dspy.OutputField()


def _distance_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _score(incident, resource):
    locality = 35 if resource.tambon == incident.tambon else 20 if resource.amphoe == incident.amphoe else 10 if resource.province == incident.province else 0
    distance = _distance_km(incident.latitude, incident.longitude, resource.latitude, resource.longitude)
    distance_score = max(0, 20 - min(distance, 100) / 5)
    stock_score = min(resource.quantity, 100) / 100 * 10
    return round(40 + locality + distance_score + stock_score, 2), distance


def _ai_explanation(incident, allocations, unmet):
    fallback = f"ระบบพบทรัพยากรที่เหมาะสม {len(allocations)} รายการ"
    if unmet:
        fallback += f" และยังมีความต้องการที่จัดสรรไม่ครบ {len(unmet)} รายการ"
    fallback += " ข้อเสนอนี้ยังไม่หักสต็อกและต้องให้เจ้าหน้าที่ยืนยัน"
    if not os.getenv("GEMINI_API_KEY"):
        return fallback
    try:
        lm = dspy.LM(os.getenv("GEMINI_MODEL", "gemini/gemini-2.5-flash"), api_key=os.environ["GEMINI_API_KEY"], temperature=0)
        safe_rows = [{"resource_id": x.resource_id, "quantity": x.allocated_quantity, "need": x.matched_need, "reason": x.reason} for x in allocations]
        with dspy.context(lm=lm):
            result = dspy.Predict(AllocationExplanation)(
                incident=json.dumps({"id": incident.id, "priority": incident.priority, "tambon": incident.tambon, "amphoe": incident.amphoe, "problem": incident.problem}, ensure_ascii=False),
                computed_proposal=json.dumps({"allocations": safe_rows, "unmet_needs": unmet}, ensure_ascii=False),
            )
        return str(result.explanation)
    except Exception:
        return fallback


def build_proposal(incident_id):
    incident = Incident.objects.get(pk=incident_id)
    resources = list(Resource.dispatchable())
    remaining = {r.resource_id: r.quantity for r in resources}
    allocations, unmet = [], []
    problem = incident.problem
    if any(word in problem for word in ("บาดเจ็บ", "ผู้ป่วย", "ยา", "แพทย์", "พยาบาล")):
        category = "Medical_EMS"
    elif any(word in problem for word in ("ติดค้าง", "อพยพ", "น้ำไหลเชี่ยว", "น้ำท่วมสูง")):
        category = "Rescue_Evacuation"
    elif any(word in problem for word in ("ถนน", "สะพาน", "ต้นไม้", "เศษซาก", "ไฟฟ้า")):
        category = "Clearance_Repair"
    elif any(word in problem for word in ("อาหาร", "น้ำดื่ม", "น้ำสะอาด", "ศูนย์พักพิง", "สุขาภิบาล")):
        category = "Relief_Supplies"
    else:
        category = "Other"
    detail = problem
    quantities = re.findall(r"\d+", problem)
    requested = incident.qty_needed if incident.qty_needed is not None else max(int(quantities[0]) if quantities else 1, 1)
    for _ in [0]:
        accepted = (
            {incident.inferred_resource}
            if incident.inferred_resource in RESOURCE_CATALOG
            else CATEGORY_RESOURCES.get(category, set())
        )
        candidates = [
            r for r in resources
            if (r.resource_name in accepted or (not accepted and r.resource_name not in RESOURCE_CATALOG))
            and remaining[r.resource_id] > 0
        ]
        ranked = sorted(((r, *_score(incident, r)) for r in candidates), key=lambda x: (-x[1], x[2], x[0].resource_id))[:10]
        still_needed = requested
        for resource, score, distance in ranked:
            if still_needed <= 0:
                break
            amount = min(still_needed, remaining[resource.resource_id])
            if amount <= 0:
                continue
            remaining[resource.resource_id] -= amount
            still_needed -= amount
            locality = "ตำบลเดียวกัน" if resource.tambon == incident.tambon else "อำเภอเดียวกัน" if resource.amphoe == incident.amphoe else "จังหวัดเดียวกัน"
            allocations.append(AllocationItem(
                resource_id=resource.resource_id, resource_name=resource.resource_name,
                allocated_quantity=amount, available_quantity=resource.quantity,
                matched_need=detail, tambon=resource.tambon, amphoe=resource.amphoe,
                score=score, reason=f"ประเภทสอดคล้อง อยู่{locality} ระยะทางประมาณ {distance:.1f} กม.",
            ))
        if still_needed:
            unmet.append(f"{detail}: ขาดอีก {still_needed}")
    warnings = ["ข้อเสนอนี้ยังไม่หักจำนวนทรัพยากร", "พิกัดทรัพยากรในข้อมูล mock บางรายการซ้ำกัน ควรให้เจ้าหน้าที่ตรวจสอบระยะทาง"]
    explanation = _ai_explanation(incident, allocations, unmet)
    return AllocationProposal(incident_id=incident.id, priority=incident.priority, allocations=allocations, unmet_needs=unmet, warnings=warnings, explanation=explanation)
