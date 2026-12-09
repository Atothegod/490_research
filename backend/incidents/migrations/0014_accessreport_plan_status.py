from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("incidents", "0013_resourceplandraft")]

    operations = [
        migrations.AddField(
            model_name="resourceplandraft",
            name="status",
            field=models.CharField(
                choices=[("DRAFT", "ร่าง"), ("APPROVED", "อนุมัติแล้ว"), ("CLOSED", "ปิดแผน")],
                default="DRAFT", max_length=10,
            ),
        ),
        migrations.CreateModel(
            name="AccessReport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=100)),
                ("latitude", models.DecimalField(db_index=True, decimal_places=7, max_digits=10)),
                ("longitude", models.DecimalField(decimal_places=7, max_digits=10)),
                ("status", models.CharField(
                    choices=[("REPORTED", "รอยืนยัน"), ("CONFIRMED", "ยืนยันแล้ว"), ("RESOLVED", "หมดผล")],
                    default="REPORTED", max_length=10,
                )),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("incident", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, to="incidents.incident")),
            ],
        ),
    ]
