import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0011_conversation_citizen_session")]

    operations = [
        migrations.CreateModel(
            name="EvacuationShelter",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=200)),
                ("address", models.TextField()),
                ("latitude", models.DecimalField(decimal_places=6, max_digits=9, validators=[
                    django.core.validators.MinValueValidator(-90), django.core.validators.MaxValueValidator(90),
                ])),
                ("longitude", models.DecimalField(decimal_places=6, max_digits=9, validators=[
                    django.core.validators.MinValueValidator(-180), django.core.validators.MaxValueValidator(180),
                ])),
                ("status", models.CharField(
                    choices=[("unknown", "ยังไม่ยืนยัน"), ("open", "เปิดรับ"), ("full", "เต็ม"), ("closed", "ปิด")],
                    default="unknown", max_length=10,
                )),
                ("available_spaces", models.PositiveIntegerField(blank=True, null=True)),
                ("contact", models.CharField(blank=True, max_length=120)),
                ("accessibility", models.TextField(blank=True)),
                ("source", models.CharField(help_text="หน่วยงานหรือผู้ยืนยันข้อมูล", max_length=200)),
                ("source_url", models.URLField(blank=True)),
                ("status_verified_at", models.DateTimeField(blank=True, null=True)),
                ("access_notes", models.TextField(blank=True, help_text="ข้อจำกัดหรือทางเข้าที่หน่วยงานแจ้ง")),
                ("access_verified_at", models.DateTimeField(blank=True, null=True)),
            ],
        ),
    ]
