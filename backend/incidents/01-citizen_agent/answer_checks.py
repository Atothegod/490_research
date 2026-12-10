"""User-visible summaries of location checks, derived from returned evidence."""

from django.utils.dateparse import parse_datetime


CHECK_LABELS = {
    "nearby_shelters": "ตรวจสถานะศูนย์พักพิง",
    "shelter_access_updates": "ตรวจประกาศทางเข้า",
    "nearby_water_levels": "ตรวจระดับน้ำจาก ThaiWater",
}


def _time(value):
    measured = parse_datetime(value) if value else None
    return measured.strftime("%d/%m/%Y %H:%M น.") if measured else "ไม่ระบุเวลา"


def summarize_check(tool, data):
    if tool == "nearby_shelters":
        shelters = data["shelters"]
        open_shelters = [row for row in shelters if row["status"].lower() == "open"]
        if open_shelters:
            nearest = open_shelters[0]
            places = nearest.get("available_spaces")
            capacity = f" · ที่ว่าง {places} คน" if places is not None else " · ยังไม่ทราบที่ว่าง"
            detail = (f"{nearest['name']} เปิดรับ{capacity} · "
                      f"ยืนยัน {_time(nearest.get('verified_at'))}")
        else:
            detail = "ยังไม่พบศูนย์ใกล้หมุดที่มีข้อมูลยืนยันว่าเปิดรับ"
        return {"label": CHECK_LABELS[tool], "detail": detail}
    if tool == "shelter_access_updates":
        updates = data["updates"]
        if updates:
            latest = max(updates, key=lambda row: row.get("verified_at") or "")
            detail = (f"พบประกาศสำหรับ {latest['shelter']} "
                      f"ยืนยัน {_time(latest.get('verified_at'))} · ข้อมูลครอบคลุมเฉพาะทางเข้าที่ประกาศ")
        else:
            detail = "ไม่พบประกาศทางเข้าที่เพิ่งยืนยัน จึงยังยืนยันเส้นทางเดินทางไม่ได้"
        return {"label": CHECK_LABELS[tool], "detail": detail}
    if tool == "nearby_water_levels":
        readings = data.get("readings", [])
        if readings:
            nearest = readings[0]
            detail = (f"สถานี {nearest['station']} วัดได้ {nearest['level_msl_m']:g} ม.รทก. "
                      f"เมื่อ {_time(nearest.get('measured_at'))}")
            if not nearest["recent"]:
                detail += " · ข้อมูลเกิน 2 ชั่วโมง"
        elif data["status"] == "source_unavailable":
            detail = "ยังอ่านข้อมูล ThaiWater ไม่ได้"
        else:
            detail = "ไม่พบข้อมูลสถานีวัดน้ำใกล้หมุด"
        return {"label": CHECK_LABELS[tool], "detail": detail}
    raise ValueError(f"Unknown location check: {tool}")
