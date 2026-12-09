from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0010_resource_transport")]

    operations = [
        migrations.AddField(
            model_name="incident", name="status",
            field=models.CharField(
                max_length=12, default="REPORTED",
                choices=[
                    ("REPORTED", "รับแจ้งแล้ว"), ("REVIEWING", "กำลังตรวจสอบ"),
                    ("DISPATCHED", "ส่งทีมแล้ว"), ("RESOLVED", "ปิดเคสแล้ว"),
                ],
            ),
        ),
        migrations.AddField(
            model_name="incident", name="public_status_note",
            field=models.CharField(max_length=500, blank=True, help_text="ข้อความที่แชร์กับผู้แจ้งได้"),
        ),
        migrations.AddField(
            model_name="incident", name="status_updated_at",
            field=models.DateTimeField(null=True, blank=True),
        ),
        migrations.CreateModel(
            name="LineEvent",
            fields=[("event_id", models.CharField(max_length=64, primary_key=True, serialize=False))],
        ),
    ]
