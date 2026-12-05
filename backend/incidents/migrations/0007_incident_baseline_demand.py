import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0006_incident_problem_text")]

    operations = [
        migrations.AddField("incident", "external_incident_id", models.CharField(blank=True, max_length=80, null=True, unique=True)),
        migrations.AddField("incident", "reported_at", models.DateTimeField(blank=True, null=True)),
        migrations.AlterField("incident", "reported_at", models.DateTimeField(blank=True, default=django.utils.timezone.now, null=True)),
        migrations.AddField("incident", "problem_desc", models.TextField(blank=True, default=""), preserve_default=False),
        migrations.AddField("incident", "baseline_tax_id", models.CharField(blank=True, default="", max_length=80), preserve_default=False),
        migrations.AddField("incident", "vulnerable_groups", models.JSONField(blank=True, default=dict)),
        migrations.AddField("incident", "affected_people", models.PositiveIntegerField(blank=True, null=True)),
        migrations.AddField("incident", "explicit_request", models.CharField(blank=True, default="", max_length=120), preserve_default=False),
        migrations.AddField("incident", "inferred_resource", models.CharField(blank=True, default="", max_length=120), preserve_default=False),
        migrations.AddField("incident", "qty_needed", models.PositiveIntegerField(blank=True, null=True)),
        migrations.AddField("incident", "access_constraints", models.JSONField(blank=True, default=list)),
    ]
