import json
import os

import dspy

from .schemas import IncidentAssessment, PlanReview


class DemandExtractionSignature(dspy.Signature):
    """คุณเป็นนักวิเคราะห์ภารกิจภัยพิบัติ แปลงรายงานเหตุเป็นความต้องการทรัพยากรแบบมีโครงสร้าง
    ใช้เฉพาะ resource_type ใน catalog ห้ามสร้างทรัพยากรหรือข้อเท็จจริงใหม่
    quantity ต้องอิงจำนวนคน/สิ่งของในข้อความ ถ้าไม่ระบุให้ประมาณอย่างอนุรักษ์นิยมตามความเร่งด่วน
    แยก constraints, missing_information และ evidence ที่เป็นข้อความสั้นจากข้อมูลต้นฉบับ
    ห้ามเปิดเผย chain-of-thought ให้คืนเฉพาะเหตุผลเชิงหลักฐานในฟิลด์ที่กำหนด
    ต้องคืน assessment ให้ครบทุก incident_id และห้ามเปลี่ยน incident_id
    """
    incidents_json: str = dspy.InputField()
    resource_catalog: str = dspy.InputField()
    assessments: list[IncidentAssessment] = dspy.OutputField()


class PlanReviewSignature(dspy.Signature):
    """ตรวจร่างแผนจัดสรรภัยพิบัติจากข้อมูลที่คำนวณแล้ว อธิบายภาษาไทยกระชับ
    ห้ามแก้จำนวน Resource ID ลำดับ หรือพิกัด ห้ามสร้างข้อเท็จจริงใหม่
    ระบุความเสี่ยง สมมติฐาน และสิ่งที่เจ้าหน้าที่ควรตรวจสอบก่อนอนุมัติ
    ไม่แสดง chain-of-thought ให้แสดงเฉพาะ audit rationale ที่อ้างอิงข้อมูลในร่างแผน
    """
    computed_plan_json: str = dspy.InputField()
    review: PlanReview = dspy.OutputField()


def _lm():
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    return dspy.LM(os.getenv("GEMINI_MODEL", "gemini/gemini-2.5-flash"), api_key=key, temperature=0)


def extract_assessments(incidents):
    lm = _lm()
    if not lm:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    payload = [{
        "incident_id": row.id, "problem": row.problem, "reported_priority": row.priority,
        "vulnerable_people": row.vulnerable_people, "location": row.location,
        "tambon": row.tambon, "amphoe": row.amphoe,
    } for row in incidents]
    catalog = ["การแพทย์", "กำลังคน", "ยานพาหนะทางน้ำ", "ยานพาหนะทางบก", "อาหารและสิ่งของยังชีพ", "เครื่องกำเนิดไฟฟ้า"]
    with dspy.context(lm=lm):
        result = dspy.Predict(DemandExtractionSignature)(
            incidents_json=json.dumps(payload, ensure_ascii=False),
            resource_catalog=json.dumps(catalog, ensure_ascii=False),
        )
    return [IncidentAssessment.model_validate(x) for x in result.assessments]


def review_plan(plan_payload):
    lm = _lm()
    if not lm:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    with dspy.context(lm=lm):
        result = dspy.Predict(PlanReviewSignature)(computed_plan_json=json.dumps(plan_payload, ensure_ascii=False))
    return PlanReview.model_validate(result.review)

