from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("incidents", "0004_linesession")]

    operations = [
        migrations.CreateModel(
            name="TaxonomyRun",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("version", models.PositiveIntegerField(unique=True)),
                ("status", models.CharField(choices=[("DRAFT", "Draft"), ("PUBLISHED", "Published"), ("ARCHIVED", "Archived"), ("CANCELLED", "Cancelled")], default="DRAFT", max_length=12)),
                ("prompt", models.TextField()),
                ("model_name", models.CharField(blank=True, max_length=120)),
                ("source_incident_count", models.PositiveIntegerField(default=0)),
                ("metadata", models.JSONField(default=dict)),
                ("raw_response", models.JSONField(default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("published_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"ordering": ["-version"]},
        ),
        migrations.CreateModel(
            name="TaxonomyCategory",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("external_cluster_id", models.CharField(max_length=80)),
                ("name", models.CharField(max_length=240)),
                ("description", models.TextField(blank=True)),
                ("color", models.CharField(default="#1268a8", max_length=16)),
                ("run", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="categories", to="incidents.taxonomyrun")),
            ],
            options={"ordering": ["external_cluster_id"]},
        ),
        migrations.CreateModel(
            name="IncidentClassification",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("confidence", models.FloatField(blank=True, null=True)),
                ("x", models.FloatField(blank=True, null=True)),
                ("y", models.FloatField(blank=True, null=True)),
                ("source_text", models.TextField(blank=True)),
                ("manually_overridden", models.BooleanField(default=False)),
                ("category", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="classifications", to="incidents.taxonomycategory")),
                ("incident", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="classifications", to="incidents.incident")),
                ("run", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="classifications", to="incidents.taxonomyrun")),
            ],
        ),
        migrations.AddConstraint(model_name="taxonomycategory", constraint=models.UniqueConstraint(fields=("run", "external_cluster_id"), name="unique_taxonomy_cluster_per_run")),
        migrations.AddConstraint(model_name="incidentclassification", constraint=models.UniqueConstraint(fields=("run", "incident"), name="unique_incident_classification_per_run")),
    ]
