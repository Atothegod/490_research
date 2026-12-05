from django.db import migrations, models


def copy_problem_text(apps, schema_editor):
    Incident = apps.get_model("incidents", "Incident")
    for incident in Incident.objects.all().iterator():
        problems = incident.problems if isinstance(incident.problems, list) else []
        incident.problem = "; ".join(str(value).strip() for value in problems if str(value).strip()) or "ไม่ระบุปัญหา"
        incident.save(update_fields=["problem"])


class Migration(migrations.Migration):
    dependencies = [("incidents", "0005_taxonomy_workflow")]

    operations = [
        migrations.AddField(model_name="incident", name="problem", field=models.TextField(default="")),
        migrations.RunPython(copy_problem_text, migrations.RunPython.noop),
        migrations.RemoveField(model_name="incident", name="problems"),
        migrations.RemoveField(model_name="incident", name="needs"),
        migrations.AlterField(model_name="incident", name="problem", field=models.TextField()),
    ]
