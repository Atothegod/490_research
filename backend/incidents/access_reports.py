"""Report gating and proximity alerts for approved resource plans."""

import re
from datetime import timedelta
from math import asin, cos, degrees, radians, sin, sqrt

from django.utils import timezone

from .models import AccessReport, ResourcePlanDraft


BLOCKAGES = {
    "สะพานขาด": r"สะพาน\s*(?:ขาด|พัง|ถล่ม)",
    "ถนนปิดหรือผ่านไม่ได้": r"(?:ถนน|เส้นทาง)\s*(?:ขาด|ปิด|ถูกตัด)|รถ[^\s,.!?]{0,15}ผ่านไม่ได้",
    "สิ่งกีดขวางถนน": r"(?:ดินถล่ม|ต้นไม้ล้ม)\s*(?:ขวาง|ทับ|ปิด)\s*(?:ถนน|ทาง)",
    "น้ำท่วมถนน": r"น้ำ\s*ท่วม\s*(?:ถนน|ผิวจราจร)",
}
NON_REPORT = re.compile(r"ถ้า|สมมุติ|สมมติ|หรือเปล่า|ไหม|ยังไม่ยืนยัน|ไม่ได้ปิด|ไม่ขาด|ผ่านได้แล้ว|เปิดทางแล้ว")
RADIUS_KM = 1
REPORT_MAX_AGE = timedelta(hours=24)


def record_access_report(incident, message):
    """Return a gate decision without looking up plans in the citizen request."""
    kind = next((label for label, pattern in BLOCKAGES.items() if re.search(pattern, message)), None)
    if not kind or NON_REPORT.search(message):
        return {"should_check_plan_impact": False, "reason": "ไม่พบข้อมูลการปิดกั้นทางเข้าที่ชัดเจน"}
    if not incident.is_same_as_login_location or incident.latitude is None or incident.longitude is None:
        return {"should_check_plan_impact": False, "reason": "ยังไม่มีพิกัดจุดที่ได้รับผลกระทบ"}

    report, created = AccessReport.objects.get_or_create(
        incident=incident,
        defaults={"kind": kind, "latitude": incident.latitude, "longitude": incident.longitude},
    )
    changed = (report.kind, report.latitude, report.longitude) != (
        kind, incident.latitude, incident.longitude,
    )
    if not created and changed:
        report.kind = kind
        report.latitude = incident.latitude
        report.longitude = incident.longitude
        report.status = AccessReport.Status.REPORTED
        report.save(update_fields=["kind", "latitude", "longitude", "status", "updated_at"])
    return {
        "should_check_plan_impact": created or changed,
        "reason": "พบรายงานการเข้าถึงใหม่หรือเปลี่ยนแปลง" if created or changed else "มีรายงานจุดนี้แล้ว",
    }


def _distance_km(lat, lon, report):
    other_lat, other_lon = float(report.latitude), float(report.longitude)
    value = (sin(radians(other_lat - lat) / 2) ** 2
             + cos(radians(lat)) * cos(radians(other_lat))
             * sin(radians(other_lon - lon) / 2) ** 2)
    return 6371 * 2 * asin(sqrt(min(1, value)))


def plan_access_alerts(draft):
    """Evaluate current reports when staff open an approved plan document."""
    if draft.status != ResourcePlanDraft.Status.APPROVED:
        return []

    recent = AccessReport.objects.exclude(status=AccessReport.Status.RESOLVED).filter(
        updated_at__gte=timezone.now() - REPORT_MAX_AGE,
    )
    alerts = {}
    destinations = {
        step["incident_id"]: (step["incident_lat"], step["incident_lon"])
        for step in draft.payload.get("dispatch_steps", [])
    }
    for incident_id, (lat, lon) in destinations.items():
        lat_margin = degrees(RADIUS_KM / 6371)
        nearby = recent.filter(latitude__range=(lat - lat_margin, lat + lat_margin))
        longitude_scale = cos(radians(abs(lat) + lat_margin))
        if longitude_scale > 0:
            lon_margin = lat_margin / longitude_scale
            if -180 <= lon - lon_margin and lon + lon_margin <= 180:
                nearby = nearby.filter(longitude__range=(lon - lon_margin, lon + lon_margin))
        for report in nearby.order_by("-updated_at", "pk"):
            distance = _distance_km(lat, lon, report)
            if distance > RADIUS_KM:
                continue
            alert = alerts.setdefault(report.pk, {
                "report": report,
                "reason": f"พบรายงาน{report.kind}ใกล้จุดส่งกำลัง โปรดตรวจทางเข้า",
                "incident_ids": [],
            })
            alert["incident_ids"].append(incident_id)
    return list(alerts.values())
