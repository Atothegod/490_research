import csv
import uuid
from pathlib import Path
from django.db import migrations, models

HATYAI_CASES = [
    ("10000000-0000-4000-8000-000000000001", 7.008425, 100.473208, "CRITICAL", "คูเต่า", "บริเวณริมคลองอู่ตะเภา", ["น้ำล้นคลองอู่ตะเภา", "ประชาชนติดอยู่ในบ้าน"], [{"category":"Rescue_Evacuation","detail":"เรืออพยพ","quantity":2}], ["ผู้สูงอายุ","เด็กเล็ก"]),
    ("10000000-0000-4000-8000-000000000002", 6.9961, 100.4582, "HIGH", "ควนลัง", "ชุมชนใกล้สนามบินหาดใหญ่", ["น้ำท่วมถนนประมาณ 80 ซม.", "รถเล็กสัญจรไม่ได้"], [{"category":"Relief_Supplies","detail":"อาหารและน้ำดื่ม","quantity":25}], ["ผู้สูงอายุ"]),
    ("10000000-0000-4000-8000-000000000003", 7.0064, 100.4987, "HIGH", "คอหงส์", "ชุมชนเชิงเขาคอหงส์", ["น้ำป่าไหลเข้าชุมชน", "ไฟฟ้าดับบางพื้นที่"], [{"category":"Medical_EMS","detail":"ทีมปฐมพยาบาล","quantity":1}], ["ผู้ป่วยเรื้อรัง"]),
    ("10000000-0000-4000-8000-000000000004", 7.0018, 100.4708, "MEDIUM", "หาดใหญ่", "ตลาดกิมหยงและพื้นที่ใกล้เคียง", ["น้ำรอการระบาย", "ร้านค้าได้รับความเสียหาย"], [{"category":"Clearance_Repair","detail":"เครื่องสูบน้ำ","quantity":3}], []),
    ("10000000-0000-4000-8000-000000000005", 6.9485, 100.4749, "MEDIUM", "บ้านพรุ", "ชุมชนริมถนนกาญจนวนิช", ["ต้นไม้ล้มกีดขวางถนน"], [{"category":"Clearance_Repair","detail":"ทีมตัดต้นไม้","quantity":1}], []),
    ("10000000-0000-4000-8000-000000000006", 7.0728, 100.5065, "LOW", "น้ำน้อย", "พื้นที่เกษตรใกล้คลอง", ["น้ำเข้าพื้นที่เกษตร"], [{"category":"Relief_Supplies","detail":"กระสอบทราย","quantity":100}], []),
]

def reset_and_import(apps, schema_editor):
    Conversation = apps.get_model("incidents", "Conversation")
    Message = apps.get_model("incidents", "Message")
    Incident = apps.get_model("incidents", "Incident")
    Resource = apps.get_model("incidents", "Resource")
    Conversation.objects.all().delete()
    for uid, lat, lon, priority, tambon, landmark, problems, needs, vulnerable in HATYAI_CASES:
        conversation = Conversation.objects.create(id=uuid.UUID(uid))
        Message.objects.create(conversation=conversation, role="user", content=f"ขอแจ้งเหตุ ต.{tambon} อ.หาดใหญ่ จ.สงขลา")
        Message.objects.create(conversation=conversation, role="assistant", content="รับแจ้งเหตุแล้ว ระบบกำลังประสานทรัพยากรในพื้นที่")
        Incident.objects.create(conversation=conversation, latitude=lat, longitude=lon, priority=priority, tambon=tambon, amphoe="หาดใหญ่", province="สงขลา", location=landmark, problems=problems, needs=needs, vulnerable_people=vulnerable, is_same_as_login_location=True)
    csv_path = Path(__file__).resolve().parent.parent / "data" / "mock_resources_tambon_songkhla_100.csv"
    with csv_path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            Resource.objects.update_or_create(resource_id=row["resource_id"], defaults={"resource_name":row["resource_name"],"tambon":row["tambon"],"amphoe":row["amphoe"],"province":row["province"],"quantity":int(row["quantity"]),"status":row["status"],"latitude":row["lat"],"longitude":row["lon"]})

class Migration(migrations.Migration):
    dependencies = [("incidents", "0002_seed_demo_incidents")]
    operations = [
        migrations.AddField(model_name="incident", name="tambon", field=models.CharField(blank=True, max_length=120)),
        migrations.AddField(model_name="incident", name="amphoe", field=models.CharField(blank=True, max_length=120)),
        migrations.AddField(model_name="incident", name="province", field=models.CharField(blank=True, max_length=120)),
        migrations.CreateModel(name="Resource", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("resource_id", models.CharField(max_length=20, unique=True)), ("resource_name", models.CharField(max_length=200)),
            ("tambon", models.CharField(max_length=120)), ("amphoe", models.CharField(max_length=120)), ("province", models.CharField(max_length=120)),
            ("quantity", models.PositiveIntegerField(default=0)), ("status", models.TextField()),
            ("latitude", models.DecimalField(decimal_places=7, max_digits=10)), ("longitude", models.DecimalField(decimal_places=7, max_digits=10)),
        ], options={"ordering":["province","amphoe","tambon","resource_id"]}),
        migrations.RunPython(reset_and_import, migrations.RunPython.noop),
    ]
