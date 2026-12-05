import uuid

from django.db import migrations


CASES = [
    ("00000000-0000-4000-8000-000000000001", 13.7466, 100.5347, "CRITICAL", "ชุมชนริมคลอง เขตคลองเตย กรุงเทพฯ", ["น้ำท่วมสูงถึงชั้น 1", "มีผู้ป่วยติดเตียงออกจากบ้านไม่ได้"], [{"category": "Rescue_Evacuation", "detail": "เรืออพยพ", "quantity": 1}, {"category": "Medical_EMS", "detail": "ทีมแพทย์พร้อมออกซิเจน", "quantity": 1}], ["ผู้ป่วยติดเตียง", "ผู้สูงอายุ"]),
    ("00000000-0000-4000-8000-000000000002", 14.0208, 100.5250, "HIGH", "ซอยคลองหลวง 17 ต.คลองหนึ่ง ปทุมธานี", ["น้ำท่วมประมาณ 80 ซม.", "ไฟฟ้าถูกตัด"], [{"category": "Relief_Supplies", "detail": "ถุงยังชีพและน้ำดื่ม", "quantity": 12}], ["เด็กเล็ก", "ผู้สูงอายุ"]),
    ("00000000-0000-4000-8000-000000000003", 18.7883, 98.9853, "MEDIUM", "ต.ช้างเผือก อ.เมือง เชียงใหม่", ["ต้นไม้ใหญ่ล้มขวางถนน", "รถไม่สามารถสัญจรได้"], [{"category": "Clearance_Repair", "detail": "ทีมตัดต้นไม้และรถยก", "quantity": 1}], []),
    ("00000000-0000-4000-8000-000000000004", 7.0086, 100.4747, "HIGH", "ชุมชนใกล้คลอง ร.5 อ.หาดใหญ่ สงขลา", ["น้ำไหลเข้าบ้านอย่างรวดเร็ว", "ประชาชนติดอยู่ชั้น 2"], [{"category": "Rescue_Evacuation", "detail": "เรือท้องแบน", "quantity": 2}], ["หญิงตั้งครรภ์", "เด็กเล็ก"]),
    ("00000000-0000-4000-8000-000000000005", 16.4322, 102.8236, "LOW", "บ้านโนนม่วง อ.เมือง ขอนแก่น", ["หลังคาบ้านเสียหายจากพายุ"], [{"category": "Relief_Supplies", "detail": "ผ้าใบคลุมหลังคา", "quantity": 4}], []),
    ("00000000-0000-4000-8000-000000000006", 12.9236, 100.8825, "MEDIUM", "ซอยเขาตาโล เมืองพัทยา ชลบุรี", ["ดินสไลด์ปิดทางเข้าชุมชนบางส่วน"], [{"category": "Clearance_Repair", "detail": "รถตักดิน", "quantity": 1}], ["ผู้สูงอายุ"]),
    ("00000000-0000-4000-8000-000000000007", 15.2290, 104.8570, "CRITICAL", "ชุมชนวารินชำราบ อุบลราชธานี", ["ระดับน้ำเพิ่มต่อเนื่อง", "ผู้ประสบเหตุติดบนหลังคา 5 คน"], [{"category": "Rescue_Evacuation", "detail": "ทีมกู้ภัยพร้อมเรือ", "quantity": 1}], ["เด็กเล็ก"]),
    ("00000000-0000-4000-8000-000000000008", 8.0863, 98.9063, "LOW", "ต.อ่าวนาง อ.เมือง กระบี่", ["ไฟฟ้าดับหลังพายุ", "เสาไฟเอียง"], [{"category": "Clearance_Repair", "detail": "ช่างไฟฟ้าตรวจสอบเสาไฟ", "quantity": 1}], []),
]


def seed(apps, schema_editor):
    Conversation = apps.get_model("incidents", "Conversation")
    Message = apps.get_model("incidents", "Message")
    Incident = apps.get_model("incidents", "Incident")
    for uid, lat, lon, priority, location, problems, needs, vulnerable in CASES:
        conversation, created = Conversation.objects.get_or_create(id=uuid.UUID(uid))
        if created:
            Message.objects.create(conversation=conversation, role="user", content=f"ขอแจ้งเหตุที่ {location}")
            Message.objects.create(conversation=conversation, role="assistant", content="รับแจ้งเหตุแล้ว ระบบได้บันทึกข้อมูลเพื่อประสานความช่วยเหลือ")
        Incident.objects.update_or_create(
            conversation=conversation,
            defaults={"latitude": lat, "longitude": lon, "priority": priority, "location": location,
                      "problems": problems, "needs": needs, "vulnerable_people": vulnerable,
                      "is_same_as_login_location": True},
        )


def unseed(apps, schema_editor):
    Conversation = apps.get_model("incidents", "Conversation")
    Conversation.objects.filter(id__in=[uuid.UUID(case[0]) for case in CASES]).delete()


class Migration(migrations.Migration):
    dependencies = [("incidents", "0001_initial")]
    operations = [migrations.RunPython(seed, unseed)]
