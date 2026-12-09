from django.db import migrations

from incidents.taxonomy_response import matched_assignments, normalize_taxonomy, store_taxonomy


def restore_taxonomy_groups(apps, schema_editor):
    database = schema_editor.connection.alias
    TaxonomyRun = apps.get_model("incidents", "TaxonomyRun")
    Incident = apps.get_model("incidents", "Incident")

    for run in TaxonomyRun.objects.using(database).filter(categories__isnull=True).iterator():
        normalized = normalize_taxonomy(run.raw_response)
        ids = set()
        for item in normalized["assignments"]:
            incident_id = str(item.get("id", item.get("case_id")))
            if incident_id.isdecimal() and len(incident_id) <= 19:
                ids.add(int(incident_id))
        incidents = {
            str(incident.id): incident
            for incident in Incident.objects.using(database).filter(id__in=ids)
        }
        assignments = list(matched_assignments(normalized, incidents))
        if assignments:
            store_taxonomy(run, normalized, incidents, assignments)
            if not run.model_name:
                run.model_name = str(normalized["metadata"].get("gemini_model") or "")
                run.save(using=database, update_fields=["model_name"])


class Migration(migrations.Migration):
    dependencies = [("incidents", "0009_songkhla_resource_inventory")]

    operations = [migrations.RunPython(restore_taxonomy_groups, migrations.RunPython.noop)]
