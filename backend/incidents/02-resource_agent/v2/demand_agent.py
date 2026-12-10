import json
import os
import re

import dspy

from ...resource_catalog import LEGACY_RESOURCE_TYPES, RESOURCE_CATALOG
from .schemas import CARGO_TYPES, IncidentAssessment, PlanReview


class DemandExtractionSignature(dspy.Signature):
    """คุณเป็นนักวิเคราะห์ภารกิจภัยพิบัติ แปลงรายงานเหตุเป็นความต้องการทรัพยากรแบบมีโครงสร้าง
    ใช้เฉพาะ resource_type ใน catalog ห้ามสร้างทรัพยากรหรือข้อเท็จจริงใหม่
    ใช้หน่วยจาก catalog ถ้าระบุว่าหน่วยตามรายงาน ให้คงหน่วยที่พบในรายงาน
    quantity ต้องอิงจำนวนคน/สิ่งของในข้อความ ถ้าไม่ระบุให้ประมาณอย่างอนุรักษ์นิยมตามความเร่งด่วน
    แยก constraints, missing_information และ evidence ที่เป็นข้อความสั้นจากข้อมูลต้นฉบับ
    ห้ามเปิดเผย chain-of-thought ให้คืนเฉพาะเหตุผลเชิงหลักฐานในฟิลด์ที่กำหนด
    หากเป็นรายงานข้อจำกัดการเข้าถึงอย่างเดียว ให้คืน demands ว่าง
    ต้องคืน assessment ให้ครบทุก incident_id และห้ามเปลี่ยน incident_id
    """
    incidents_json: str = dspy.InputField()
    resource_catalog: str = dspy.InputField()
    assessments: list[IncidentAssessment] = dspy.OutputField()


class PlanReviewSignature(dspy.Signature):
    """ตรวจร่างแผนจัดสรรภัยพิบัติจากข้อมูลที่คำนวณแล้ว อธิบายภาษาไทยกระชับ
    ห้ามแก้จำนวน Resource ID ลำดับ หรือพิกัด ห้ามสร้างข้อเท็จจริงใหม่
    ศูนย์พักพิงที่มีสถานะ PENDING_CAPACITY_CHECK เป็นคำแนะนำรอตรวจสอบที่ว่าง
    ระบุความเสี่ยง สมมติฐาน และสิ่งที่เจ้าหน้าที่ควรตรวจสอบก่อนอนุมัติ
    ไม่แสดง chain-of-thought ให้แสดงเฉพาะ audit rationale ที่อ้างอิงข้อมูลในร่างแผน
    """
    computed_plan_json: str = dspy.InputField()
    review: PlanReview = dspy.OutputField()


class ProvincialDemandSignature(DemandExtractionSignature):
    """สกัดข้อมูลความต้องการเพื่อร่างแผนจังหวัดจากข้อมูลที่ผู้แจ้งระบุไว้
    ใช้ชนิดและหน่วยในรายการทรัพยากร บันทึกเฉพาะจำนวนที่มีหลักฐานว่าขอจริง
    หากมีหลายรายการหรือจำนวนไม่ชัด ให้คืนรายการว่างเพื่อให้เจ้าหน้าที่ตรวจสอบ
    คืน incident_id เดิมและเหตุผลสั้น ๆ จากรายงาน ห้ามยกระดับความเร่งด่วนจากการเดา
    """


def _lm(*, bounded=False):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    limits = {"timeout": 15, "num_retries": 0} if bounded else {}
    return dspy.LM(os.getenv("GEMINI_MODEL", "gemini/gemini-2.5-flash"), api_key=key, temperature=0, **limits)


def extract_assessments(incidents, *, for_province=False):
    lm = _lm(bounded=for_province)
    if not lm:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    payload = []
    for row in incidents:
        item = {
            "incident_id": row.id, "problem": row.problem, "reported_priority": row.priority,
            "tambon": row.tambon, "amphoe": row.amphoe, "explicit_request": row.explicit_request,
            "affected_people": row.affected_people, "access_constraints": row.access_constraints,
            "inferred_resource": row.inferred_resource, "qty_needed": row.qty_needed,
        }
        if for_province:
            for field in ("problem", "explicit_request"):
                item[field] = re.sub(r"\+?\d(?:[\d .()-]{6,}\d)", "[ปกปิดเบอร์ติดต่อ]", item[field] or "")
        else:
            item.update(vulnerable_people=row.vulnerable_people, location=row.location,
                        problem_desc=row.problem_desc)
        payload.append(item)
    catalog = {**dict.fromkeys(LEGACY_RESOURCE_TYPES, "หน่วย"), **RESOURCE_CATALOG}
    catalog.update({kind: "หน่วยตามรายงาน" for kind in sorted(CARGO_TYPES - catalog.keys())})
    with dspy.context(lm=lm):
        result = dspy.Predict(ProvincialDemandSignature if for_province else DemandExtractionSignature)(
            incidents_json=json.dumps(payload, ensure_ascii=False),
            resource_catalog=json.dumps(catalog, ensure_ascii=False),
        )
    return [IncidentAssessment.model_validate(x) for x in result.assessments]


def review_plan(plan_payload, *, bounded=False):
    lm = _lm(bounded=bounded)
    if not lm:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    with dspy.context(lm=lm):
        result = dspy.Predict(PlanReviewSignature)(computed_plan_json=json.dumps(plan_payload, ensure_ascii=False))
    return PlanReview.model_validate(result.review)

