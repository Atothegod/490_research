from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("incidents", "0010_restore_taxonomy_groups"),
        ("incidents", "0011_line_incident_tracking"),
        ("incidents", "0014_accessreport_plan_status"),
    ]

    operations = []
