from django.db import migrations, models


def require_empty_legacy_table(apps, schema_editor):
    legacy = apps.get_model("incidents", "EvacuationShelter")
    if legacy.objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("Export or transfer the existing EvacuationShelter records before removing the table.")


class Migration(migrations.Migration):
    dependencies = [("incidents", "0018_shelter")]

    operations = [
        migrations.RunPython(require_empty_legacy_table, migrations.RunPython.noop),
        migrations.AddField(
            model_name="shelter",
            name="intake_status",
            field=models.CharField(
                choices=[("unknown", "ยังไม่ยืนยัน"), ("open", "เปิดรับ"), ("full", "เต็ม"), ("closed", "ปิด")],
                default="unknown",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="shelter", name="available_spaces", field=models.PositiveIntegerField(null=True, blank=True)
        ),
        migrations.AddField(model_name="shelter", name="accessibility", field=models.TextField(blank=True)),
        migrations.AddField(model_name="shelter", name="source", field=models.CharField(max_length=200, blank=True)),
        migrations.AddField(model_name="shelter", name="source_url", field=models.URLField(blank=True)),
        migrations.AddField(
            model_name="shelter", name="status_verified_at", field=models.DateTimeField(null=True, blank=True)
        ),
        migrations.AddField(model_name="shelter", name="access_notes", field=models.TextField(blank=True)),
        migrations.AddField(
            model_name="shelter", name="access_verified_at", field=models.DateTimeField(null=True, blank=True)
        ),
        migrations.DeleteModel(name="EvacuationShelter"),
    ]
