from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0012_evacuationshelter")]

    operations = [
        migrations.CreateModel(
            name="ResourcePlanDraft",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("payload", models.JSONField()),
            ],
        ),
    ]
